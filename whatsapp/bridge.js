// Argus WhatsApp bridge — standalone Baileys connection, independent of any other agent.
// - On first run, prints a QR code to scan with WhatsApp (Link a Device).
// - Appends every incoming text message as a JSON line to ../data/wa_inbox.jsonl
// - Runs a tiny local HTTP server on 127.0.0.1:7890 so the Python daemon can send replies:
//     POST /send  { "to": "<jid>", "text": "..." }
//     POST /react { "to": "<jid>", "id": "<msgId>", "fromMe": bool, "emoji": "👀" }
//     GET  /health

const path = require('path');
const fs = require('fs');
const http = require('http');
const {
  default: makeWASocket,
  useMultiFileAuthState,
  DisconnectReason,
  fetchLatestBaileysVersion,
  normalizeMessageContent,
} = require('@whiskeysockets/baileys');
const qrcode = require('qrcode-terminal');
const qrcodePng = require('qrcode');

const DATA_DIR = path.join(__dirname, '..', 'data');
const AUTH_DIR = path.join(__dirname, 'auth');
const INBOX_FILE = path.join(DATA_DIR, 'wa_inbox.jsonl');
const PORT = 7890;

if (!fs.existsSync(DATA_DIR)) fs.mkdirSync(DATA_DIR, { recursive: true });
if (!fs.existsSync(AUTH_DIR)) fs.mkdirSync(AUTH_DIR, { recursive: true });

let sock = null;

function log(...args) {
  console.log(new Date().toISOString(), ...args);
}

// Messages that arrive while this bridge was disconnected are delivered on reconnect with upsert type 'append'
// (Baileys: `node.attrs.offline ? 'append' : 'notify'`). We accept them, but not stale ones (a long-past backlog
// or history sync), and never twice: ids already in the inbox (or seen this run) are skipped.
const MAX_OFFLINE_AGE_SEC = Number(process.env.ARGUS_MAX_OFFLINE_AGE_SEC || 6 * 3600);
const seenIds = new Set();
try {
  for (const line of fs.readFileSync(INBOX_FILE, 'utf8').split('\n').slice(-500)) {
    if (!line.trim()) continue;
    try { seenIds.add(JSON.parse(line).id); } catch (e) { /* ignore a bad line */ }
  }
} catch (e) { /* no inbox yet */ }
function remember(id) {
  seenIds.add(id);
  if (seenIds.size > 2000) seenIds.delete(seenIds.values().next().value);
}

async function start() {
  const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  const { version } = await fetchLatestBaileysVersion();

  sock = makeWASocket({
    version,
    auth: state,
    printQRInTerminal: false,
  });

  sock.ev.on('creds.update', saveCreds);

  let ownJid = null;
  let ownLid = null;

  sock.ev.on('connection.update', (update) => {
    const { connection, lastDisconnect, qr } = update;
    if (qr) {
      log('Scan this QR code with WhatsApp (Settings > Linked Devices > Link a Device):');
      qrcode.generate(qr, { small: true });
      const qrPath = path.join(DATA_DIR, 'wa_qr.png');
      qrcodePng
        .toFile(qrPath, qr, { width: 500 })
        .then(() => {
          log(`QR also saved as an image: ${qrPath} (open it and scan with your phone)`);
        })
        .catch((e) => log('failed to write QR png', e));
    }
    if (connection === 'close') {
      const statusCode = lastDisconnect?.error?.output?.statusCode;
      log('connection closed', statusCode);
      if (statusCode !== DisconnectReason.loggedOut) {
        log('reconnecting...');
        start();
      } else {
        log('Logged out. Delete the whatsapp/auth directory and restart to re-link.');
      }
    } else if (connection === 'open') {
      ownJid = sock.user?.id?.split(':')[0] + '@s.whatsapp.net';
      ownLid = sock.user?.lid?.split(':')[0] + '@lid';
      log('WhatsApp connection open. ownJid =', ownJid, 'ownLid =', ownLid);
    }
  });

  sock.ev.on('messages.upsert', ({ messages, type }) => {
    if (type !== 'notify' && type !== 'append') return;
    for (const msg of messages) {
      if (!msg.message) continue;
      if (type === 'append') {
        const age = Date.now() / 1000 - Number(msg.messageTimestamp || 0);
        if (age > MAX_OFFLINE_AGE_SEC) { log('skipped stale offline message', msg.key.remoteJid, Math.round(age / 60) + 'min old'); continue; }
      }
      if (seenIds.has(msg.key.id)) continue;
      // Disappearing-message / view-once messages wrap the real content; unwrap it.
      const content = normalizeMessageContent(msg.message) || msg.message;
      const jid = msg.key.remoteJid;
      const isSelfChat = (ownJid && jid === ownJid) || (ownLid && jid === ownLid);
      // Normally skip messages we sent ourselves (echoes) — EXCEPT in a chat
      // where you are the only human participant (self-chat, or a group you've
      // made solely for talking to this bot), where every message you send is
      // technically "fromMe" and is the only way to message the bot at all.
      const soloChatJids = (process.env.ARGUS_SOLO_CHAT_JIDS || '').split(',').filter(Boolean);
      const isSoloChat = isSelfChat || soloChatJids.includes(jid);
      if (msg.key.fromMe && !isSoloChat) continue;
      // A shared pin / live location: save it for Argus to use ("weather here").
      // Not forwarded as a chat message, so it doesn't trigger a reply.
      const loc = content.locationMessage || content.liveLocationMessage;
      if (loc && isSoloChat && loc.degreesLatitude != null) {
        const rec = {
          lat: loc.degreesLatitude,
          lon: loc.degreesLongitude,
          name: loc.name || loc.address || null,
          live: !!content.liveLocationMessage,
          updated: new Date().toISOString(),
        };
        fs.writeFileSync(path.join(DATA_DIR, 'location.json'), JSON.stringify(rec, null, 2));
        log('location saved', rec.lat, rec.lon, rec.name || '');
        continue;
      }
      const text =
        content.conversation ||
        content.extendedTextMessage?.text ||
        content.imageMessage?.caption ||
        content.videoMessage?.caption ||
        content.documentMessage?.caption ||
        null;
      if (!text) {
        // Voice notes, images without a caption, stickers, polls, edits, reactions...: not text, so not forwarded.
        // Logged (never silent) so a "missed" message can be explained.
        const kinds = Object.keys(content).filter((k) => !['reactionMessage', 'protocolMessage', 'senderKeyDistributionMessage', 'messageContextInfo'].includes(k));
        if (isSoloChat && kinds.length) log('skipped non-text message', jid, kinds.join(','));
        continue;
      }
      remember(msg.key.id);
      const record = {
        jid,
        text,
        pushName: msg.pushName || null,
        timestamp: Number(msg.messageTimestamp) || Date.now() / 1000,
        id: msg.key.id,
        fromMe: !!msg.key.fromMe,
        participant: msg.key.participant || null,
        late: type === 'append',
      };
      fs.appendFileSync(INBOX_FILE, JSON.stringify(record) + '\n');
      log('incoming', jid, text.slice(0, 80));
    }
  });
}

function startHttp() {
  const server = http.createServer((req, res) => {
    if (req.method === 'GET' && req.url === '/health') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ ok: true, connected: !!sock }));
      return;
    }
    if (req.method === 'POST' && req.url === '/send') {
      let body = '';
      req.on('data', (c) => (body += c));
      req.on('end', async () => {
        try {
          const { to, text } = JSON.parse(body);
          if (!sock) throw new Error('not connected');
          await sock.sendMessage(to, { text });
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ ok: true }));
        } catch (e) {
          res.writeHead(500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ ok: false, error: String(e) }));
        }
      });
      return;
    }
    if (req.method === 'POST' && req.url === '/react') {
      let body = '';
      req.on('data', (c) => (body += c));
      req.on('end', async () => {
        try {
          // { to: jid, id: messageId, fromMe: bool, participant?: jid, emoji: "👀" ("" removes) }
          const { to, id, fromMe, participant, emoji } = JSON.parse(body);
          if (!sock) throw new Error('not connected');
          const key = { remoteJid: to, id, fromMe: !!fromMe };
          if (participant) key.participant = participant;
          await sock.sendMessage(to, { react: { text: emoji ?? '', key } });
          res.writeHead(200, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ ok: true }));
        } catch (e) {
          res.writeHead(500, { 'Content-Type': 'application/json' });
          res.end(JSON.stringify({ ok: false, error: String(e) }));
        }
      });
      return;
    }
    res.writeHead(404);
    res.end();
  });
  server.listen(PORT, '127.0.0.1', () => log(`HTTP bridge listening on ${PORT}`));
}

start().catch((e) => log('fatal', e));
startHttp();
