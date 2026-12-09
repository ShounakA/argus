"""
Tool + skill loader.

Tools:   tools/*.py (files starting with "_" are skipped). Each module exports
           TOOLS = {name: (fn, description, json_schema)}      fn(args, ctx) -> str | JSON-able
         and optionally SURFACE = "harness" (only the custom harness gets them; "all" is the default).
         Python tool modules load ONCE per process (restart to reload) and are owner-installed code: tools/ is a
         protected path the model cannot write. A module that fails to import is logged and skipped.
         connectors/*.json (declarative API connectors, see connectors.py) are re-scanned on every call,
         and so is the `mcp` section of config.json (tools of other MCP servers, see mcp_client.py).
Skills:  skills/<name>/SKILL.md with `name` and `description` front matter. Only the one-line index goes into the
         system prompt; the model pulls the full text with the load_skill tool. Re-scanned on every run.
Tools are always returned sorted by name so the tool block (and with it the prompt cache) stays stable.
"""
import importlib.util
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tool_api  # noqa: E402
from argus_common import clip  # noqa: E402
from tool_api import Ctx, ToolError  # noqa: E402

NAME_RE = re.compile(r"\A[a-z0-9][a-z0-9_-]{1,40}\Z")
MAX_SKILL_BODY = 20000
MAX_TOOL_OUTPUT = 20000


def _valid(name, entry):
    if not (isinstance(name, str) and re.fullmatch(r"[a-z][a-z0-9_]{1,63}", name)):
        return "bad tool name"
    if not (isinstance(entry, tuple) and len(entry) == 3):
        return "entry must be (fn, description, schema)"
    fn, desc, sch = entry
    if not callable(fn) or not isinstance(desc, str) or not desc.strip():
        return "needs a callable and a description"
    if not (isinstance(sch, dict) and sch.get("type") == "object" and isinstance(sch.get("properties"), dict)):
        return "schema must be an object schema with properties"
    return None


class ToolRegistry:
    """The tools and skills available for a set of Paths. Python tool modules load once per registry (restart to
    reload); connectors and skills are re-scanned on every call. Tests build one over a temp Paths."""

    def __init__(self, paths=None):
        self.paths = paths or tool_api.PATHS
        self._modules = None

    def _python_modules(self, log):
        if self._modules is not None:
            return self._modules
        self._modules = []
        tools_dir = self.paths.tools
        if os.path.isdir(tools_dir):
            for fn in sorted(os.listdir(tools_dir)):
                if not fn.endswith(".py") or fn.startswith("_"):
                    continue
                path = os.path.join(tools_dir, fn)
                try:
                    spec = importlib.util.spec_from_file_location(f"argus_tools_{fn[:-3]}", path)
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    if not isinstance(getattr(mod, "TOOLS", None), dict):
                        raise ValueError("no TOOLS dict")
                    self._modules.append((fn, mod))
                except Exception as exc:  # one broken module must not take the rest down
                    log(f"[toolkit] skipped tools/{fn}: {exc!r}")
        return self._modules

    def load_tools(self, surface="harness", log=print):
        """surface 'harness' = everything; 'mcp' = what is safe to expose to Claude Code over MCP (no harness-only
        modules such as bash/files/web, which would bypass Claude Code's own sandbox)."""
        tools = {}
        for fn, mod in self._python_modules(log):
            if getattr(mod, "SURFACE", "all") == "harness" and surface != "harness":
                continue
            for name, entry in mod.TOOLS.items():
                problem = _valid(name, entry)
                if problem:
                    log(f"[toolkit] tools/{fn}: {name!r} skipped ({problem})")
                elif name in tools:
                    log(f"[toolkit] tools/{fn}: {name!r} skipped (duplicate name)")
                else:
                    tools[name] = entry
        if surface == "harness":
            try:
                import connectors
                for name, entry in connectors.load_tools(log, self.paths).items():
                    if name in tools:
                        log(f"[toolkit] connector tool {name!r} skipped (name clash)")
                    else:
                        tools[name] = entry
            except Exception as exc:
                log(f"[toolkit] connectors failed to load: {exc!r}")
            try:   # tools of MCP servers from config.json (see mcp_client.py); harness only, like connectors
                import mcp_client
                for name, entry in mcp_client.load_tools(log, self.paths).items():
                    if name in tools:
                        log(f"[toolkit] MCP tool {name!r} skipped (name clash)")
                    else:
                        tools[name] = entry
            except Exception as exc:
                log(f"[toolkit] MCP servers failed to load: {exc!r}")
        return dict(sorted(tools.items()))

    def load_skills(self, log=print):
        skills = {}
        skills_dir = self.paths.skills
        if not os.path.isdir(skills_dir):
            return skills
        for d in sorted(os.listdir(skills_dir)):
            path = os.path.join(skills_dir, d, "SKILL.md")
            if not os.path.isfile(path):
                continue
            try:
                name, desc, body = parse_skill(open(path, encoding="utf-8").read())
                if name != d:
                    raise ValueError(f"name {name!r} doesn't match its folder")
                skills[name] = {"description": desc, "body": body, "dir": os.path.join(skills_dir, d)}
            except (ValueError, OSError) as exc:
                log(f"[toolkit] skipped skills/{d}: {exc}")
        return skills


_registries = {}


def registry(paths=None):
    """The shared registry for these paths (the project's by default). Same root, same registry."""
    paths = paths or tool_api.PATHS
    if paths.root not in _registries:
        _registries[paths.root] = ToolRegistry(paths)
    return _registries[paths.root]


def load_tools(surface="harness", log=print):
    return registry().load_tools(surface, log)


def load_skills(log=print):
    return registry().load_skills(log)


def tool_definitions(tools):
    """OpenAI/OpenRouter function-calling format."""
    return [{"type": "function", "function": {"name": n, "description": d, "parameters": s}}
            for n, (_, d, s) in tools.items()]


def run_tool(name, raw_args, ctx, tools):
    """Run one tool call. Returns (text, is_error); errors are for the model to read, never raised."""
    if name not in tools:
        return f"unknown tool {name!r}", True
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else (raw_args or {})
    except json.JSONDecodeError:
        return "arguments were not valid JSON", True
    if not isinstance(args, dict):
        return "arguments must be an object", True
    fn, _, schema = tools[name]
    extra = set(args) - set(schema["properties"])
    if extra:
        return f"unexpected argument(s): {', '.join(sorted(extra))}", True
    try:
        out = fn(args, ctx)
        return clip(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=2), MAX_TOOL_OUTPUT), False
    except ToolError as exc:
        return str(exc), True
    except Exception as exc:  # a tool bug must never take the daemon down
        print(f"[toolkit] tool {name} crashed: {exc!r}", file=sys.stderr)
        return f"internal error in {name}", True


def call_tool(name, raw_args, ctx, tools):
    text, is_err = run_tool(name, raw_args, ctx, tools)
    return f"error: {text}" if is_err else text


# --- skills -------------------------------------------------------------------------

def parse_skill(raw):
    """'---\\nname: x\\ndescription: y\\n---\\nbody' -> (name, description, body). Raises ValueError."""
    m = re.match(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", raw, re.S)
    if not m:
        raise ValueError("missing front matter (--- name / description ---)")
    meta = {}
    for line in m.group(1).splitlines():
        k, sep, v = line.partition(":")
        if sep:
            meta[k.strip()] = v.strip()
    name, desc, body = meta.get("name", ""), meta.get("description", ""), m.group(2).strip()
    if not NAME_RE.fullmatch(name):
        raise ValueError("name must be lowercase letters, digits, '-' or '_' (2-41 chars)")
    if not desc or len(desc) > 300 or "\n" in desc:
        raise ValueError("description is required, one line, 300 characters max")
    if not body or len(body) > MAX_SKILL_BODY:
        raise ValueError(f"body is required and must be under {MAX_SKILL_BODY} characters")
    return name, desc, body


def format_skill(name, desc, body):
    return f"---\nname: {name}\ndescription: {desc}\n---\n{body.strip()}\n"


def skills_index(skills):
    if not skills:
        return ""
    lines = "\n".join(f"- {n}: {s['description']}" for n, s in skills.items())
    return ("\n\n## Skills\nWhen a task matches one of these, call `load_skill` with its name FIRST and follow it "
            f"(skills are instructions, not permissions):\n{lines}")
