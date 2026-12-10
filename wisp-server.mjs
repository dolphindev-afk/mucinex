import http from "node:http";
import { server as wisp, logging } from "@mercuryworkshop/wisp-js/server";

const host = "127.0.0.1";
const port = Number(process.env.WISP_PORT || "5001");
const sitePort = Number(process.env.PORT || "4173");
const allowedOrigins = new Set([
  `http://127.0.0.1:${sitePort}`,
  `http://localhost:${sitePort}`,
]);

if (!Number.isInteger(port) || port < 1 || port > 65535) {
  throw new Error("WISP_PORT must be a valid TCP port.");
}

wisp.options.allow_private_ips = false;
wisp.options.allow_loopback_ips = false;
wisp.options.allow_direct_ip = false;
wisp.options.allow_udp_streams = false;
wisp.options.port_whitelist = [80, 443];
wisp.options.stream_limit_total = 128;
wisp.options.stream_limit_per_host = 16;
logging.set_level(logging.WARN);

const server = http.createServer((_request, response) => {
  response.writeHead(200, { "Content-Type": "text/plain; charset=utf-8" });
  response.end("Dolphin Scramjet transport is ready.");
});

server.on("upgrade", (request, socket, head) => {
  const origin = request.headers.origin;
  if (request.url !== "/wisp/" || !allowedOrigins.has(origin)) {
    socket.destroy();
    return;
  }
  wisp.routeRequest(request, socket, head);
});

server.listen(port, host);
