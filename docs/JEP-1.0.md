# Jayver Engine Protocol (JEP/1.0)

JEP/1.0 is a local newline-delimited JSON-RPC 2.0 protocol between Jayver and one engine process. Registry metadata is independent of this wire contract. The manifest's `jep` object declares runtime, requested permissions, hooks and UI schema; Jayver remains authoritative for permission grants.

## Transport

Jayver launches the declared process and exchanges UTF-8 JSON objects over stdin/stdout, one compact object per LF-terminated line (CRLF accepted). Stdout is protocol-only; diagnostics belong on stderr. Maximum frame size is 1 MiB. Messages follow JSON-RPC 2.0 request, response or notification forms. IDs are strings or integers and cannot be reused while outstanding. Invalid UTF-8, malformed JSON, oversized frames or invalid envelopes terminate the session.

## Handshake

Jayver sets `JAYVER_JEP_VERSION=jep/1.0`, `JAYVER_ENGINE_ID`, `JAYVER_ENGINE_VERSION` and a per-process `JAYVER_SESSION_ID` in the child environment. Secrets and grants are not command-line arguments.

Host request:
```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocol":"jep/1.0","hostVersion":"1.0.0","engineId":"sample-engine","engineVersion":"1.0.0","grantedPermissions":[],"hooks":["pre_launch"]}}
```

Engine result:
```json
{"jsonrpc":"2.0","id":1,"result":{"protocol":"jep/1.0","engineId":"sample-engine","engineVersion":"1.0.0","capabilities":{"methods":["health","hook","action","shutdown"]},"ready":true}}
```

The engine must echo the protocol and engine identity and must not claim permissions outside the grants. Jayver sends `initialized` as a notification after validation. No lifecycle or action calls occur before that notification.

## Methods

| Method | Direction | Form | Contract |
|---|---|---|---|
| `initialize` | host → engine | request | Negotiate identity, protocol, grants and hooks |
| `initialized` | host → engine | notification | Complete startup |
| `health` | host → engine | request | Return `{ "status":"ok", "uptimeMs":1234 }`; status is `ok`, `degraded` or `starting` |
| `hook` | host → engine | request | Params `{ "name":"pre_launch", "context":{} }`; result `{ "accepted":true, "data":{} }` |
| `action` | host → engine | request | Params `{ "id":"diagnose", "input":{} }`; result `{ "status":"completed", "output":{} }` |
| `shutdown` | host → engine | request | Params `{ "reason":"host_shutdown" }`; result `{ "accepted":true }` |
| `jayver/event` | host → engine | notification | Deliver a scoped, non-sensitive host event |
| `jayver/log` | engine → host | notification | Structured diagnostics; never include secrets |

Hook names must be declared in the manifest. Action IDs must exist in `jep.uiSchema.actions`. Jayver validates input/output and exposes only host-owned APIs. Manifest labels and UI declarations do not grant authority.

## Errors

| Code | Meaning |
|---:|---|
| -32700 | Parse error |
| -32600 | Invalid request |
| -32601 | Method not found |
| -32602 | Invalid params |
| -32603 | Internal error |
| -32001 | Not initialized |
| -32002 | Permission denied |
| -32003 | Unsupported protocol |
| -32004 | Engine not ready |
| -32005 | Operation timed out |
| -32006 | Resource unavailable |

Error response example: `{"jsonrpc":"2.0","id":7,"error":{"code":-32002,"message":"Permission denied","data":{"permission":"fs:instance_read"}}}`. Error data must not disclose secrets, tokens or private absolute paths.

## Timeouts and permissions

- Handshake: 10 seconds; health: 3 seconds; hooks: 10 seconds; actions: 30 seconds; shutdown grace: 5 seconds.
- On timeout, Jayver cancels the outstanding request and treats the operation as failed. A timeout does not prove that side effects were rolled back; reconcile state before retrying.
- Manifest permissions are requests only. The user must consent through Jayver's permission broker. Only granted permissions are supplied at initialization. Denied and revoked grants are enforced by host APIs.
- Filesystem, hardware, process, network and launch capabilities are mediated by Jayver and scoped to the active session. Engines receive no unrestricted launcher access.
- Unknown methods, undeclared hooks/actions, invalid frames and protocol violations are rejected. Jayver may terminate a process immediately for a security violation.
