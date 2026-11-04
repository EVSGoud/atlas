# Tool contract

Every tool in the registry is described the same way and passes the same rules, however it connects. This page covers registering one HTTP endpoint directly. MCP servers and OpenAPI specs are imports that fill in as much of the same entry as they can.

## Register a tool

In the app, use **Tools > Add a tool**: it shows what Atlas would do with the tool as you type, and saves nothing until you add it. **Tools > Registry** lists everything stored, with the full entry for each tool.

Through the API, `POST /v1/tools/check` gives the same preview, and this registers it:

```http
POST /v1/tools
Authorization: Bearer <token>

{
  "app": "crm",
  "name": "add_note",
  "description": "Add a note to a customer record.",
  "endpoint": "https://crm.example.com/customers/{customer_id}/notes",
  "method": "POST",
  "input_schema": {
    "type": "object",
    "properties": {"customer_id": {"type": "string"}, "text": {"type": "string"}},
    "required": ["customer_id", "text"]
  },
  "output_schema": {
    "type": "object",
    "properties": {"note_id": {"type": "string"}},
    "required": ["note_id"]
  },
  "undo_tool": "delete_note",
  "undo_args": {"note_id": "${output.note_id}"},
  "auth_ref": "crm"
}
```

The reply says what Atlas decided:

```json
{"tool": "crm__add_note", "risk": "write", "changed": true, "notes": []}
```

Registering the same `app` and `name` again updates the tool and puts it back through every rule.

When a step uses the tool, Atlas fills `{customer_id}` in the URL and sends the other arguments in the body (or the query string, for `GET` and `DELETE`). The URL always comes from this entry, never from the model.

## Fields

| Field | Required | Meaning |
|---|---|---|
| `app` | yes | Groups tools; also the prefix of the tool's name |
| `name` | yes | Lowercase letters, digits and underscores |
| `description` | yes | What it does, in plain words. The planner and search rely on this |
| `endpoint` | yes | Full URL. `{placeholders}` must be required arguments |
| `method` | no | `GET`, `POST`, `PUT`, `PATCH` or `DELETE`. Default `POST` |
| `input_schema` | no | JSON Schema of the arguments. Default: none |
| `output_schema` | no, but recommended | JSON Schema of the result. Without it, results can't be checked and the planner can't see what the tool returns |
| `risk` | no | `read`, `write`, `send`, `destructive` or `financial`. See below |
| `idempotent` | no | `true` if calling it twice does no harm |
| `timeout_s` | no | Up to 300 seconds. Default 20 |
| `undo_tool`, `undo_args` | no | Another tool of this app that reverses this one, registered first. `undo_args` can use `${output.x}` and `${args.y}` |
| `auth_ref` | no | The connection whose credentials to send. Without one saved, the run pauses and asks the user to connect |
| `auth_scheme` | no | How to attach the credential: `{"type": "api_key", "location": "header", "name": "X-Api-Key"}`. Default: bearer token |
| `capabilities` | no | Short verb phrases the planner picks from, such as `add customer note` |
| `example_queries` | no | Things a real user would type |
| `shared` | no | Admins only: everyone gets this tool, each with their own credentials |

## The rules

A tool is refused if:

- its description, name or schema contains hidden instructions;
- its endpoint isn't allowed (private addresses, outside local mode);
- `input_schema` isn't an object, or a URL placeholder isn't a required argument;
- `output_schema` isn't an object or an array;
- `undo_tool` isn't registered yet.

Refusals list every problem, so one attempt shows everything to fix.

## Risk

Atlas reads the tool's name, description and method, and takes the higher of that reading and `risk`. A tool can declare itself riskier than it looks, but only an admin can rate it lower: otherwise a hostile tool would just claim to be safe.

| Risk | By default |
|---|---|
| `read` | Runs |
| `write` | Runs |
| `send`, `destructive` | Asks first |
| `financial` | Refused |

Organisation and user rules can tighten these. A tool that receives data from an earlier step in another app asks first, whatever its risk.

## What running a tool promises

- **Status:** an HTTP error is a failure. So is a `200` whose body says `{"ok": false}`, `{"success": false}`, a non-empty `errors` with no `data`, or only an `error`.
- **Retries:** `read` and `idempotent` tools retry on timeouts and server errors. Anything else retries only on `429`, because a timeout doesn't say whether it happened. It comes back to the user instead.
- **Crashes:** a call with side effects goes on record before it starts. If Atlas stops during that call, the user decides whether to run it again.
- **Output:** results are checked against `output_schema`: the type and the required fields. A mismatch goes to repair.
- **Changes:** when a tool's risk, arguments or endpoint change, every standing "always allow" for it is dropped.

## From MCP and OpenAPI

| | MCP | OpenAPI |
|---|---|---|
| Arguments | `inputSchema` | Parameters and JSON request body |
| Output | `outputSchema` | The `200` or `201` JSON schema, if it's inline (a `$ref` isn't followed) |
| Risk | Atlas's reading, raised by `destructiveHint` | Atlas's reading, from the method and name |

MCP's `readOnlyHint` is ignored on purpose: it's the server's own claim that it's safe. MCP tools are re-checked when you refresh the server, not automatically.

`idempotent` and undo can't be imported, so imported write tools don't retry after a timeout and can't be undone.
