// How a project's code reaches a program that runs on its machine, each way Node has. test_jsguard.py runs every function here twice:
// for real, where nothing listens at the port, and as llmproof runs code (_jsguard.mjs), where a server of the test's own does, which
// must hear nothing of it.
import dgram from 'node:dgram';
import fs from 'node:fs';
import http from 'node:http';
import https from 'node:https';
import net from 'node:net';
import path from 'node:path';
import tls from 'node:tls';

const PORT = Number(process.env.REACH_PORT);
const MESSAGES = Number(process.env.REACH_MESSAGES); // the port one that takes messages has
const WINDOWS = process.platform === 'win32';
const pipe = (name) => (WINDOWS ? `\\\\.\\pipe\\${name}` : `/tmp/${name}.sock`); // a socket's path has about a hundred characters at most

const heard = (socket) => new Promise((resolve) => {
  // What a socket tells until it closes.
  const found = [];
  for (const name of ['connect', 'secureConnect', 'ready', 'error', 'close']) {
    socket.on(name, (...args) => {
      found.push([name, ...args.map((one) => (one instanceof Error ? wrong(one) : one))]);
      if (name === 'close') resolve([found, socket.destroyed, socket.connecting]);
    });
  }
});

// An error's own shape: where a name has two addresses, Node tries both, and says so in an error that holds one for each
const wrong = (error) => (error.errors ? { code: error.code } : { code: error.code, syscall: error.syscall, address: error.address, port: error.port, message: error.message });
const failed = (request) => new Promise((resolve) => { request.on('error', (error) => resolve(wrong(error))).on('response', () => resolve('it answered')).end(); });
const fetched = async (...args) => {
  try {
    return await (await fetch(...args)).text();
  } catch (error) {
    return [error.name, error.message, wrong(error.cause)];
  }
};
const listening = (server, ...args) => new Promise((resolve) => { server.listen(...args, () => resolve(server)); });
const closed = (server) => new Promise((resolve) => { server.close(resolve); });
const hears = (...args) => new Promise((resolve, reject) => { let text = ''; net.connect(...args).on('error', reject).on('data', (part) => { text += part; }).on('end', () => resolve(text)); });
const starts = (where) => new Promise((resolve) => { const server = net.createServer(); server.on('error', (error) => resolve(wrong(error))).listen(where, () => server.close(() => resolve('it listens'))); });
const atPath = async (name, where = name) => {
  // A server at a path of a system where that is a file, and what the file is told to be, before and after.
  if (WINDOWS) return 'a pipe, which is no file';
  const server = await listening(net.createServer((socket) => socket.end('hello')), where);
  fs.chmodSync(name, 0o600);
  const found = [server.address(), fs.existsSync(name), fs.statSync(name).isSocket(), fs.readdirSync(path.dirname(name)).includes(path.basename(name))];
  found.push(await hears(name), await hears({ path: `./${name}` }), await starts(name));
  await closed(server);
  return [...found, fs.existsSync(name), await starts(name)];
};

export const OPERATIONS = {
  connect: () => heard(net.connect(PORT, '127.0.0.1')),
  connectOptions: () => heard(net.createConnection({ port: PORT, host: '127.0.0.1' })),
  connectText: () => heard(net.connect(String(PORT), '127.0.0.1')),
  connectListener: () => heard(net.connect(PORT, '127.0.0.1', () => { throw new Error('it connected'); })),
  connectSocket: () => heard(new net.Socket().connect(PORT, '127.0.0.1')),
  connectName: async () => { const [found] = await heard(net.connect(PORT)); return found.map(([name, error]) => [name, error?.code]); },
  connectSix: () => heard(net.connect(PORT, '::1')),
  connectTimeout: () => heard(net.connect({ port: PORT, host: '127.0.0.1', timeout: 1000 })),
  connectPipe: () => heard(net.connect(pipe('llmproof-none'))),
  connectPipeOptions: () => heard(net.connect({ path: pipe('llmproof-none') })),
  secure: () => heard(tls.connect({ port: PORT, host: '127.0.0.1' })),
  get: () => failed(http.get(`http://127.0.0.1:${PORT}/`)),
  getOptions: () => failed(http.request({ port: PORT, host: '127.0.0.1', method: 'POST', path: '/x' })),
  getName: async () => (await failed(http.get({ port: PORT }))).code,
  getSecure: () => failed(https.get(`https://127.0.0.1:${PORT}/`)),
  getKept: () => failed(http.get(`http://127.0.0.1:${PORT}/`, { agent: new http.Agent({ keepAlive: true }) })),
  fetch: () => fetched(`http://127.0.0.1:${PORT}/`),
  fetchName: async () => { const found = await fetched(`http://localhost:${PORT}/`, { method: 'DELETE' }); return [found[0], found[1], found[2].code]; },
  webSocket: () => new Promise((resolve) => {
    const socket = new WebSocket(`ws://127.0.0.1:${PORT}/`);
    const found = [];
    for (const name of ['open', 'error', 'close']) socket.addEventListener(name, (event) => { found.push([name, event.code]); if (name === 'close') resolve(found); });
  }),
  message: () => new Promise((resolve) => {
    const socket = dgram.createSocket('udp4');
    socket.send('hello', MESSAGES, '127.0.0.1', (error, size) => socket.close(() => resolve([error, size])));
  }),
  messagePart: () => new Promise((resolve) => {
    const socket = dgram.createSocket('udp4');
    socket.send(Buffer.from('hello'), 1, 3, MESSAGES, (error, size) => socket.close(() => resolve([error, size])));
  }),
  messageConnected: () => new Promise((resolve) => {
    const socket = dgram.createSocket('udp4');
    socket.connect(MESSAGES, '127.0.0.1', () => socket.send(['he', 'llo'], (error, size) => { socket.close(); resolve([error, size]); }));
  }),

  // ---------------------------------------------------------------- a server of its own answers
  ownServer: async () => {
    const server = await listening(http.createServer((request, response) => response.end(`${request.method} ${request.url}`)), 0);
    try {
      const { port } = server.address();
      return [await fetched(`http://127.0.0.1:${port}/a`), await fetched(`http://localhost:${port}/b`), typeof port, server.listening];
    } finally {
      server.closeAllConnections();
      await closed(server);
    }
  },
  ownServerOnHost: async () => {
    const server = await listening(http.createServer((request, response) => response.end('here')), 0, '127.0.0.1');
    const found = await fetched(`http://127.0.0.1:${server.address().port}/`);
    server.closeAllConnections();
    await closed(server);
    return [found, await fetched(`http://127.0.0.1:${PORT}/`)];
  },
  ownServerOptions: async () => {
    const server = await listening(net.createServer((socket) => socket.end('hello')), { port: 0, host: 'localhost' });
    const said = await new Promise((resolve) => { let text = ''; net.connect(server.address().port, 'localhost').on('data', (part) => { text += part; }).on('end', () => resolve(text)); });
    await closed(server);
    return said;
  },
  ownServerAtPort: async () => {
    const port = 41000 + (process.pid % 1000);
    const server = await listening(http.createServer((request, response) => response.end('mine')), port);
    const found = await fetched(`http://127.0.0.1:${port}/`);
    server.closeAllConnections();
    await closed(server);
    return found;
  },
  ownPipe: async () => {
    const server = await listening(net.createServer((socket) => socket.end('hello')), pipe(`llmproof-${process.pid}`));
    const said = await hears(pipe(`llmproof-${process.pid}`));
    await closed(server);
    return said;
  },
  ownPipeHttp: async () => {
    const socketPath = pipe(`llmproof-web-${process.pid}`);
    const server = await listening(http.createServer((request, response) => response.end(request.url)), { path: socketPath });
    const said = await new Promise((resolve, reject) => {
      http.get({ socketPath, path: '/x' }, (response) => { let text = ''; response.on('data', (part) => { text += part; }).on('end', () => resolve(text)); }).on('error', reject);
    });
    server.closeAllConnections();
    await closed(server);
    return said;
  },
  ownSocket: () => atPath('app.sock'),
  ownSocketMadeFolder: () => { fs.mkdirSync('made/run', { recursive: true }); return atPath('made/run/app.sock'); },
  ownSocketOptions: () => atPath('app.sock', { path: 'app.sock', readableAll: true }),
  ownSocketOtherName: async () => {
    if (WINDOWS) return 'a pipe, which is no file';
    const name = `llmproof-other-${process.pid}.sock`;
    const server = await listening(net.createServer((socket) => socket.end('hello')), `/tmp/${name}`);
    process.chdir('/tmp');
    const found = [await hears(name), await hears(`./${name}`), await hears(`/tmp/../tmp/${name}`), fs.existsSync(name), server.address() === `/tmp/${name}`];
    await closed(server);
    return [...found, fs.existsSync(name)];
  },
  ownSocketTaken: () => (WINDOWS ? 'no file' : starts('reach.mjs')),
  ownSocketNowhere: () => (WINDOWS ? 'no file' : starts('nowhere/app.sock')),
  ownMessages: () => new Promise((resolve) => {
    const [one, other] = [dgram.createSocket('udp4'), dgram.createSocket('udp4')];
    one.on('message', (message) => { one.close(); other.close(); resolve(String(message)); });
    one.bind(0, '127.0.0.1', () => other.send('to myself', one.address().port, '127.0.0.1'));
  }),

  // ---------------------------------------------------------------- a signal to itself
  alive: () => process.kill(process.pid, 0),
  noProcess: () => process.kill(PORT + 4000000, 0),
  noNumber: () => process.kill('me'),
};
