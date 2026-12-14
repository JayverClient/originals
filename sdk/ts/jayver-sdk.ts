/** Zero-dependency engine-side SDK for Jayver Engine Protocol JEP/1.0. */
import { EventEmitter } from "node:events";
import { createInterface } from "node:readline";
export type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
type Handler = (payload: Record<string, Json>) => Json | Promise<Json>;
type Message = { jsonrpc: "2.0"; id?: number | string | null; method?: string; params?: Record<string, Json>; result?: Json; error?: { code: number; message: string; data?: Json } };
export class JayverError extends Error {
  constructor(public code: number, message: string, public data?: Json) { super(message); this.name = "JayverError"; }
}
export class JayverSDK extends EventEmitter {
  readonly protocol = "jep/1.0";
  engineId = process.env.JAYVER_ENGINE_ID ?? "";
  readonly sessionId = process.env.JAYVER_SESSION_ID ?? "";
  grantedPermissions = new Set<string>();
  private actions = new Map<string, Handler>();
  private hooks = new Map<string, Handler>();
  private events = new Map<string, Handler>();
  private startedAt = Date.now();
  private input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  private closed = false;
  constructor() { super(); this.input.on("line", line => void this.dispatch(line)); this.input.on("close", () => { this.closed = true; this.emit("close"); }); }
  onAction(id: string, handler: Handler): this { this.actions.set(id, handler); return this; }
  onHook(name: string, handler: Handler): this { this.hooks.set(name, handler); return this; }
  onEvent(name: string, handler: Handler): this { this.events.set(name, handler); return this; }
  log(level: "debug" | "info" | "warn" | "error", message: string, fields: Record<string, Json> = {}): void { this.notify("jayver/log", { level, message, fields }); }
  notify(method: string, params: Record<string, Json> = {}): void { this.write({ jsonrpc: "2.0", method, params }); }
  close(): void { this.closed = true; this.input.close(); }
  private async dispatch(line: string): Promise<void> {
    if (this.closed) return;
    if (Buffer.byteLength(line, "utf8") > 1_048_576) { this.fail(null, -32600, "Frame exceeds 1 MiB"); this.close(); return; }
    let message: Message;
    try {
      message = JSON.parse(line) as Message;
      if (!message || message.jsonrpc !== "2.0" || (message.method !== undefined && typeof message.method !== "string")) throw new Error();
    } catch { this.fail(null, -32700, "Parse error"); this.close(); return; }
    if (!message.method) return;
    const id = message.id, p = message.params ?? {};
    try {
      let result: Json;
      switch (message.method) {
        case "initialize":
          if (p.protocol !== this.protocol) throw new JayverError(-32003, "Unsupported protocol");
          if (this.engineId && p.engineId !== this.engineId) throw new JayverError(-32602, "Engine identity mismatch");
          this.engineId = String(p.engineId ?? this.engineId);
          this.grantedPermissions = new Set(Array.isArray(p.grantedPermissions) ? p.grantedPermissions.filter((v): v is string => typeof v === "string") : []);
          result = { protocol: this.protocol, engineId: this.engineId, engineVersion: process.env.JAYVER_ENGINE_VERSION ?? "0.0.0", capabilities: { methods: ["health", "hook", "action", "shutdown"] }, ready: true }; break;
        case "initialized": this.emit("initialized"); return;
        case "health": result = { status: "ok", uptimeMs: Date.now() - this.startedAt }; break;
        case "hook": {
          const fn = this.hooks.get(String(p.name ?? "")); if (!fn) throw new JayverError(-32601, "Hook not registered");
          result = { accepted: true, data: await fn((p.context ?? {}) as Record<string, Json>) ?? {} }; break;
        }
        case "action": {
          const fn = this.actions.get(String(p.id ?? "")); if (!fn) throw new JayverError(-32601, "Action not registered");
          result = { status: "completed", output: await fn((p.input ?? {}) as Record<string, Json>) ?? {} }; break;
        }
        case "jayver/event": {
          const fn = this.events.get(String(p.name ?? "")); if (fn) await fn((p.data ?? {}) as Record<string, Json>); return;
        }
        case "shutdown": if (id !== undefined) this.write({ jsonrpc: "2.0", id, result: { accepted: true } }); this.close(); return;
        default: throw new JayverError(-32601, "Method not found");
      }
      if (id !== undefined) this.write({ jsonrpc: "2.0", id, result });
    } catch (e) {
      if (id !== undefined) e instanceof JayverError ? this.fail(id, e.code, e.message, e.data) : this.fail(id, -32603, "Internal error");
    }
  }
  private write(message: Message): void {
    const line = JSON.stringify(message);
    if (Buffer.byteLength(line, "utf8") > 1_048_576) throw new Error("Outgoing frame exceeds protocol limit");
    process.stdout.write(line + "\n");
  }
  private fail(id: number | string | null, code: number, message: string, data?: Json): void {
    const error: { code: number; message: string; data?: Json } = { code, message };
    if (data !== undefined) error.data = data;
    this.write({ jsonrpc: "2.0", id, error });
  }
}
