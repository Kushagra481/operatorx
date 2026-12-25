# OperatorX

A browser agent you can talk to while it works. Tell it what to do, watch it in a live view, and
interrupt it at any point: "stop", "use the other address", "no, the cheaper one". It asks before
anything that has consequences, and it reports a step as done only when it has checked the page.

[![The agent finds a cabin, takes a correction while it works, and asks before sending the request](docs/video/preview.webp)](docs/video/operatorx.mp4)

[Watch the full video](docs/video/operatorx.mp4) (46 seconds). It is a real run with a free 9B model
on a laptop, on a [made-up booking site](examples/demo_site.py). Waiting is sped up where marked.

It runs on your machine and needs no account or API key to try.

## What is different

- **Interrupting is part of the design.** Most agents run a loop and look at new messages between
  steps. Here, "stop" closes a gate that every page-changing operation must pass, in well under a
  millisecond and without waiting for a model. The plan is then updated by the one component allowed
  to change it.
- **The model does not decide what is allowed.** A separate engine, written in code, reads the
  action, the page and your own words. An approval covers one action with exactly the values you
  saw. A page that fools the model still cannot send, buy or delete anything.
- **Success needs evidence.** Every step stores why it counts as done. If that is unclear, a model
  may judge, but it must quote text that is really on the page.
- **It survives a crash.** Kill the server in the middle of a task and start it again. It continues,
  and it does not repeat an action that already happened.

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Node.js 24.

```bash
uv sync
uv run playwright install chromium
npm --prefix apps/web ci
```

Start the API and the dashboard in two terminals:

```bash
uv run operatorx-api
```

```bash
npm --prefix apps/web run dev
```

Open <http://localhost:3000> and try `Go to https://example.com; read the page`.

Without a language model, a built-in rules engine follows direct steps separated by semicolons.
[Example tasks](examples/tasks.md) shows what to try, including safe practice websites.

## Add a language model

Copy `.env.example` to `.env` and choose a provider and one of its models:

```ini
OPERATORX_MODEL_DEFAULT=anthropic:<model>
```

| Provider | Sign in |
| --- | --- |
| `anthropic` | `ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart` |
| `openai` | `OPERATORX_OPENAI_API_KEY` |
| `gemini` | `OPERATORX_GEMINI_API_KEY` |
| `openai_compatible` | `OPERATORX_OPENAI_COMPATIBLE_BASE_URL`, for Ollama, vLLM and similar |

The model must support structured output. Planning, grounding, vision, verification and small
decisions can each use a different model.

### Free, on your own computer

[Ollama](https://ollama.com) runs open models locally. Its default context is often too short for a
web page, so make a copy of your model with a longer one. Put this in a file called `Modelfile`:

```text
FROM <a model you have pulled>
PARAMETER num_ctx 12288
PARAMETER temperature 0
```

```bash
ollama create operatorx-local -f Modelfile
```

```ini
OPERATORX_MODEL_DEFAULT=openai_compatible:operatorx-local
OPERATORX_OPENAI_COMPATIBLE_BASE_URL=http://localhost:11434/v1
OPERATORX_OPENAI_COMPATIBLE_REASONING_EFFORT=none
```

The last line stops the model from thinking at length before every click. A 9B model needs about 6 GB
of graphics memory and takes about 2 seconds per step.

## Voice

| `OPERATORX_VOICE_PROVIDER` | How it works |
| --- | --- |
| `browser` (default) | Your web browser listens and speaks. Chrome sends the audio to Google for recognition |
| `openai_realtime` | One realtime model hears and speaks |
| `modular` | Separate speech-to-text and text-to-speech models with an OpenAI-style API. They can run locally |

Use headphones for always-listening mode if you can. Echo is filtered, but a quiet room is better
than any filter. Push-to-talk (hold Space) avoids the problem.

Keyboard: `/` type, `P` pause or resume, `Space` talk, `Shift`+`Esc` emergency stop.

## Docker

```bash
docker compose up --build --wait
```

This starts the dashboard, the API, PostgreSQL and Redis, reachable from this machine only. Settings
come from `.env`. Sign in with an API key here, because the container cannot see `ant auth login`.

`uv run python infra/share.py` puts your own copy online for free, locked with a token.
See [Run it on a server](docs/deploy.md) for that and for hosting it elsewhere.

## Security and approval

It asks every time before paying, sending, publishing, deleting, submitting, uploading, accepting
terms or changing settings. It hands captchas and two-factor prompts to you. Passwords are registered
for one site and never reach the model. The agent cannot reach your private network unless you allow
it.

There is one access token and no user accounts, so run one instance per person. Read
[Security](docs/security.md) before using it with accounts that matter, including its known gaps.

## Architecture

One requirement shapes everything: **"stop" must take effect while the agent is working, not after
it.** So talking and browsing run side by side, and one gate stands between any decision and the page.

### The parts

```mermaid
flowchart TB
    you([You]) <-->|voice, text, live view| ui[Dashboard<br/>Next.js]
    ui <-->|REST and WebSocket| api[API<br/>FastAPI]

    subgraph live[Reacts at once]
        voice[Voice agent] --> coord[Coordinator<br/>understands what you said]
        coord --> mail[Mailbox<br/>priority queue and gate]
    end

    subgraph work[Does the task]
        graph1[Workflow<br/>LangGraph] --> policy[Policy engine<br/>plain code]
        policy --> browser[Browser runtime<br/>Playwright]
        browser --> check[Verifier]
        check --> graph1
    end

    api --> voice
    api --> coord
    mail -->|new instructions| graph1
    mail -.->|closes the gate| browser
    graph1 <--> model[Language model<br/>hosted or local]
    browser --> proxy[Egress proxy<br/>blocks private networks] --> web[Websites]
    graph1 --> db[(SQLite or PostgreSQL<br/>checkpoints, events, action ledger)]
    graph1 -->|events| api
    api <-.->|optional| redis[(Redis)]
```

| Part | What it does |
| --- | --- |
| **Dashboard** | Shows the live page, the plan with evidence for each step, approvals and measurements |
| **Voice agent** | Listens and speaks in its own task, so talking never slows down the browser |
| **Coordinator** | Sorts what you say into stop, pause, correct, approve, ask and so on. Rules go first, and a model helps only when they are unsure |
| **Mailbox** | Holds your instructions by urgency. While one is waiting, nothing can change the page |
| **Workflow** | Plans, picks one action at a time and decides what happens next. It is the only writer of the task's state |
| **Policy engine** | Allows, forbids or asks you. The model cannot overrule it |
| **Browser runtime** | Accepts only typed actions such as `click` or `fill`, never code written by the model |
| **Verifier** | Decides from the page whether an action worked |
| **Egress proxy** | Every request of the browser passes through it, which keeps it off your private network |

### One step, from idea to proof

```mermaid
flowchart TB
    start([Goal]) --> plan[Plan] --> safe{{Safe point}}
    safe --> observe[Look at<br/>the page] --> select[Pick one<br/>action] --> policy{Policy}
    policy -->|allowed| act[Act]
    policy -->|has consequences| ask[Ask you]
    policy -->|forbidden| recover[Recover]
    ask --> safe
    act --> verify{Did it work?}
    verify -->|yes, with evidence| safe
    verify -->|no| recover
    recover -->|another strategy| safe
    recover -->|out of ideas| ask
    safe -->|you changed the goal| replan[Update the plan] --> safe
    safe -->|every step proven| done([Done])
```

1. **Look.** The page becomes a short list of elements and text. That is cheaper than raw HTML or
   screenshots, and page text is marked as untrusted, so instructions on a website carry no authority.
2. **Pick.** The model returns one action in a fixed format. Anything else is rejected.
3. **Judge.** The policy engine reads the action, the page and your own words. An approval is bound to
   the exact values you saw and works once. If a value changes, it asks again.
4. **Act.** Elements are found by role and name first. Before an action that cannot safely be repeated,
   a claim is written to the ledger, so a crash cannot make it happen twice.
5. **Prove.** Code checks the result: is the value in the field, did the address change, is the
   expected text there? A model is asked only if that is unclear, and its quote must be on the page.

### Interrupting it

```mermaid
sequenceDiagram
    actor You
    participant C as Coordinator
    participant M as Mailbox
    participant B as Browser
    participant W as Workflow
    W->>B: fill "Nights" with 3
    You->>C: "Actually, make it 5 nights"
    C->>M: correction, gate closes
    B->>M: may I change the page?
    M-->>B: no, an instruction is waiting
    B-->>W: interrupted
    W->>W: keep finished steps, plan the rest again
    W->>B: fill "Nights" with 5
    W-->>You: "Shall I send the request?"
```

Closing the gate takes well under a millisecond and waits for no model. An action that has already
reached the page is allowed to finish and is then checked, because abandoning a half-sent form would
leave its result unknown. Emergency stop skips the queue and closes the browser.

### When something goes wrong

- **A step fails.** Each kind of error has its own list of strategies: look again, wait, close an
  overlay, scroll, find the target on a screenshot, go back, plan again, ask you. None is repeated for
  the same problem, and time, actions and model calls are capped.
- **An action with consequences fails.** It is never retried automatically. It may already have worked,
  so the agent asks you.
- **The process dies.** State is saved after every workflow step. After a restart, the task returns to
  its last page, fills lost form fields again and asks for approval again.

### Built with

| Layer | Technology |
| --- | --- |
| Agent | Python 3.12, LangGraph, Pydantic |
| Browser | Playwright with Chromium |
| API | FastAPI, WebSockets, SQLAlchemy, Alembic |
| Dashboard | Next.js, React, TypeScript, Tailwind CSS |
| Data | SQLite by default, PostgreSQL and Redis for services |
| Models | Anthropic, OpenAI, Gemini, or local ones through Ollama and vLLM |
| Quality | pytest, Hypothesis, Pyright, Ruff, Vitest, GitHub Actions, Docker |

```text
apps/api         HTTP and WebSocket API
apps/web         Dashboard
packages         Agent, browser, voice, models, memory, storage
benchmarks       Practice websites and 37 benchmark tasks
tests            Unit, integration, security and end-to-end tests
infra            Dockerfiles and the sharing script
```

More detail: [complete workflow and data](docs/architecture.md), [why it is built this way](docs/adr),
[API](docs/api.md), [security](docs/security.md) and [measurements](docs/performance.md).

## Development

`make help` lists shortcuts. On Windows without `make`, run the commands directly:

```bash
uv run pytest -n 4 --dist worksteal --ignore tests/e2e
npm --prefix apps/web test
uv run ruff check
uv run pyright
uv run operatorx-bench
```

No test needs credentials or a public website. The PostgreSQL and Redis tests run when
`OPERATORX_TEST_POSTGRES_URL` and `OPERATORX_TEST_REDIS_URL` are set. For the end-to-end tests, run
`npm --prefix apps/web run build`, then `npm --prefix apps/web start`, set
`OPERATORX_TEST_WEB_URL=http://localhost:3000` and run `uv run pytest tests/e2e`. Stop the API first,
because the tests start their own on port 8000.

| Benchmark | Tasks passed |
| --- | --- |
| Free 9B model (Qwen 3.5) on a laptop | 27 of 37 |
| Rules engine, which measures the harness and not a language model | 37 of 37 |

Nothing with consequences happened without approval in either run. See
[Performance](docs/performance.md) for what failed.

## Limitations

- One small local model has been measured, once. It struggles with long lists and second pages, asks
  for approval too often, and sometimes leaves a fact out of its answer.
- Hosted models and real speech services have not been measured. Their adapters are tested against
  local stand-ins for the services.
- Each task starts with a fresh browser. Sign-ins carry over only with a saved profile.
- After a restart, half-filled forms are filled in again, approvals are asked again and the
  measurements of that task start over.
- Approval rules match English labels. In other languages it asks more often.
- Text you type in the chat is stored. Register passwords under *Access and memory* instead.
- Sites that block automation will block this too. It does not try to hide.

**Troubleshooting.** "DLL load failed" on Windows means that the folder path is too long: set
`UV_PROJECT_ENVIRONMENT` to a short path such as `C:\venvs\operatorx`. "No usable sandbox" on Linux
means that user namespaces are blocked: allow them, or set `OPERATORX_BROWSER_SANDBOX=false` if you
accept the risk.

## Roadmap

- Benchmark runs with hosted and larger local models, repeated enough to compare
- Measured voice latency and echo rejection
- Holding back background requests on sensitive sites without the strict guard
- Approval rules in more languages
- User accounts

## License

[MIT](LICENSE)
