# API

Base path `/api/v1`. While the API runs, an interactive reference is at `http://localhost:8000/docs`.
When `OPERATORX_API_TOKEN` is set, send `Authorization: Bearer <token>`. Errors are
`{"detail": "..."}`.

## REST

| Request | Body | Result |
| --- | --- | --- |
| `POST /sessions` | `{"browser_profile": "work"}` or `{}` | 201, session. Naming a profile saves its sign-ins |
| `GET /sessions/{id}` | | Session with its tasks |
| `DELETE /sessions/{id}` | | 204. Stops the task and deletes the history |
| `POST /sessions/{id}/messages` | `{"text": "..."}` | 202, `{"intent": "..."}`. Same as speaking |
| `POST /sessions/{id}/secrets` | `{"name", "value", "domain"}` | 201. The value is never returned |
| `POST /sessions/{id}/files` | multipart `file`, up to 20 MB | 201. The agent may offer to upload it |
| `POST /tasks` | `{"session_id", "goal"}` | 201, task |
| `GET /tasks/{id}` | | Status, result, plan, pending approval, metrics |
| `POST /tasks/{id}/pause` | `{"reason": ""}` | 202 |
| `POST /tasks/{id}/resume` | | 202 |
| `POST /tasks/{id}/cancel` | `{"immediate": false}` | 202. `true` is the emergency stop |
| `POST /tasks/{id}/approve` | `{"approval_id", "decision": "approve" or "reject"}` | 202 |
| `POST /tasks/{id}/instructions` | `{"text": "..."}` | 202, recognised intent |
| `GET /tasks/{id}/events?after_seq=0&limit=200` | | `{"events", "next_after", "more"}` |
| `GET /memory`, `DELETE /memory` | | Preferences and past tasks |
| `PUT`, `DELETE /memory/preferences/{key}` | `{"value": "..."}` | 204 |
| `GET /browser-profiles`, `DELETE /browser-profiles/{name}` | | Saved sign-ins |
| `GET /config` | | Models, voice provider, limits |
| `GET /health` | | `ok` or `degraded`. Never needs a token |

A command for a finished task, or an `approval_id` that is not the pending one, returns 409. A task
started while another runs in the same session waits its turn. Changing requests are limited to 120
per minute per client (429).

```bash
api=http://localhost:8000/api/v1
session=$(curl -s -X POST $api/sessions -H 'content-type: application/json' -d '{}' | jq -r .id)
curl -s -X POST $api/tasks -H 'content-type: application/json' \
  -d "{\"session_id\": \"$session\", \"goal\": \"Go to https://example.com; read the page\"}"
```

## WebSocket

`ws://localhost:8000/ws/v1/sessions/{session_id}?after_seq=0`

First the server replays every stored event after `after_seq`, then it continues live without a gap.
To reconnect, pass the last `seq` you processed. With a token, offer the subprotocols
`operatorx.v1` and `bearer.<token>`.

### Events

```json
{
  "version": 1,
  "event_id": "evt_…",
  "seq": 42,
  "type": "verification.completed",
  "ts": "2026-12-24T17:51:03.120Z",
  "session_id": "ses_…",
  "task_id": "task_…",
  "correlation_id": "ins_…",
  "payload": {}
}
```

`seq` counts up by one per session. It is `null` for events that are delivered live but not stored.
`correlation_id` links an effect to the instruction that caused it.

| Group | Types |
| --- | --- |
| Task | `task.created`, `.started`, `.paused`, `.resumed`, `.waiting`, `.goal_updated`, `.completed`, `.failed`, `.cancelled`, `plan.updated` |
| Browser | `browser.observation`, `browser.action.started`, `.completed`, `.failed`, `browser.screenshot`¹ |
| Decisions | `approval.required`, `approval.received`, `policy.blocked`, `recovery.attempted`, `verification.completed` |
| Conversation | `instruction.received`, `conversation.message` |
| Voice | `voice.state`¹, `voice.transcript.partial`¹, `voice.transcript.final`, `voice.output.started`, `voice.output.audio`¹, `voice.output.completed`, `voice.interrupted`, `voice.error` |
| Measurements | `metrics.updated` |

¹ Live only.

### Messages you can send

| Message | Meaning |
| --- | --- |
| `{"type": "say", "text": "..."}` | A typed instruction |
| `{"type": "voice.start", "mode": "continuous" or "push_to_talk"}` | Start listening |
| Binary frame | 16-bit mono PCM at 24 kHz, up to 64 KB |
| `{"type": "voice.end_turn"}` | Push-to-talk released |
| `{"type": "voice.interrupt"}`, `{"type": "voice.stop"}` | Silence the voice, or turn it off |
| `{"type": "voice.transcript", "text", "final", "utterance_id"}` | Speech your browser recognised |
| `{"type": "voice.output_done", "utterance_id"}` | Your browser finished speaking |
| `{"type": "browser.input", "input": {"kind": "click", "x", "y"}}` | Use the page yourself. Also `scroll`, `text`, `key`. Only while paused or waiting for you |

### Close codes

| Code | Meaning |
| --- | --- |
| 4401 | Token or origin not accepted |
| 4404 | No such session |
| 4408 | You read too slowly. Reconnect with `after_seq` |
| 4409 | Another server owns this session |
