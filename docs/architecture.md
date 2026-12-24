# Architecture

OperatorX listens to a person and drives a web browser at the same time. The design follows from one
requirement: **a word like "stop" must take effect while the agent is working, not after it.**

## System

```mermaid
flowchart LR
    subgraph client[Your web browser]
        UI[Dashboard<br/>Next.js]
    end
    subgraph api[API process]
        WS[REST and WebSocket]
        VA[Voice agent]
        CO[Session coordinator]
        MB[(Mailbox<br/>priority queue and gate)]
        AC[Task actor<br/>the only writer]
        LG[LangGraph workflow]
        PE[Policy engine]
        BR[Browser runtime]
        PX[Egress proxy]
        BUS[Event bus]
    end
    MODEL[Model provider]
    SPEECH[Voice provider]
    DB[(PostgreSQL or SQLite<br/>checkpoints, events, ledger, memory)]
    RD[(Redis, optional<br/>relay, leases, rate limits)]
    SITES[Websites]

    UI <-->|text, audio, events, frames| WS
    WS --> VA --> CO
    WS --> CO
    VA <--> SPEECH
    CO -->|classified instruction| MB
    MB -->|closes the gate at once| BR
    MB --> AC --> LG
    LG --> PE
    LG --> BR --> PX --> SITES
    LG <--> MODEL
    LG --> DB
    LG --> BUS --> WS
    BUS --> DB
    BUS <--> RD
```

| Package | Responsibility |
| --- | --- |
| `operatorx.agent` | Typed state, graph, planning, policy, verification, recovery |
| `operatorx.browser` | Typed actions, observations, grounding, sessions, network policy, secrets |
| `operatorx.models` | Model interface, provider adapters, routing by role, cost |
| `operatorx.voice` | Voice interface, provider adapters, speech detection, echo filter |
| `operatorx.runtime` | Coordinator, task actor, voice agent, narrator. Joins the packages above |
| `operatorx.memory`, `operatorx.storage` | What is remembered, and how anything is stored |
| `operatorx.events`, `operatorx.shared` | Event envelope and bus; configuration, logging, redaction, telemetry |
| `operatorx_api` | HTTP and WebSocket surface |
| `operatorx_bench` | Practice websites and the benchmark |

`tests/unit/test_architecture.py` fails the build when a package imports from a layer above it.

## Workflow

Two subgraphs run under a supervisor. Every arrow is an explicit edge in
`packages/operatorx/agent/graph/builder.py`, and routing functions read state only, so each
transition is tested without a browser or a model.

```mermaid
stateDiagram-v2
    [*] --> planning
    state planning {
        [*] --> interpret_request
        interpret_request --> retrieve_context
        retrieve_context --> create_plan
        create_plan --> [*]
    }
    state execution {
        [*] --> execute_action
        execute_action --> detect_state_change
        detect_state_change --> verify_outcome
        verify_outcome --> [*]
    }
    planning --> safe_point
    planning --> request_user_input: goal unclear
    safe_point --> handle_voice_instruction: instruction waiting
    safe_point --> await_user: paused or waiting
    safe_point --> replan: goal changed
    safe_point --> observe_browser: work left
    safe_point --> finalize_task: done or stopped
    handle_voice_instruction --> safe_point
    handle_voice_instruction --> replan: goal changed
    handle_voice_instruction --> finalize_task: cancelled
    handle_voice_instruction --> request_user_input: approval refused
    observe_browser --> select_action
    observe_browser --> request_user_input: captcha or sign-in
    select_action --> evaluate_policy
    select_action --> safe_point: step already done
    evaluate_policy --> execution: allowed
    evaluate_policy --> request_user_approval: consequential
    evaluate_policy --> recover_from_failure: forbidden
    execution --> safe_point: verified
    execution --> recover_from_failure: failed
    recover_from_failure --> safe_point: strategy applied
    recover_from_failure --> replan
    recover_from_failure --> request_user_input: strategies exhausted
    replan --> safe_point
    request_user_approval --> await_user
    request_user_input --> await_user
    await_user --> safe_point: instruction arrives
    finalize_task --> [*]
```

Every browser node can also end the task (a budget ran out) or ask for help; those edges are left
out of the picture. `await_user` uses LangGraph's `interrupt()`. The state is checkpointed after
every step with `durability="sync"`, so a killed process continues from the last finished node.

## Talking while it works

```mermaid
sequenceDiagram
    actor User
    participant Voice as Voice agent
    participant Co as Coordinator
    participant Mail as Mailbox
    participant Run as Browser runtime
    participant Graph as Task actor and graph

    Graph->>Run: click "Next"
    Voice-->>User: "Filling in the form"
    User->>Voice: "Stop, use the other address"
    Voice-->>Voice: silence speech output
    Voice->>Co: partial transcript starts with "stop"
    Co->>Mail: hold()
    Note over Mail,Run: Nothing that changes a page can start now
    Voice->>Co: final transcript
    Co->>Co: classify (rules first, model if unsure)
    Co->>Mail: put(MODIFY_GOAL), lift the hold
    Run->>Mail: check() before the next action
    Mail-->>Run: an instruction is waiting, do not act
    Run-->>Graph: interrupted
    Graph->>Graph: safe_point, handle_voice_instruction, replan
    Graph-->>User: "Okay, updating the plan"
```

- **Two paths.** Closing the gate takes well under a millisecond and never waits for a model or a
  graph step. Updating the goal and the plan happens in the graph, by its only writer.
- **Safe points.** `Mailbox.check()` runs immediately before every browser operation that can change
  something. An operation that has already reached the page is allowed to finish and is then
  verified: abandoning a half-sent form would leave its result unknown.
- **Priority.** Emergency stop, cancel, pause and reject outrank approve and resume, so "yes… no,
  stop" stops.
- **Emergency stop** skips the queue. It closes the browser first and settles the state afterwards.
- **Pause or cancel.** Pausing keeps the browser and the plan, and lets you use the page yourself.
  Cancelling is final.
- Speech is narrated by a separate task that drops stale remarks, so talking never delays the
  browser.

## Checking and recovering

```mermaid
flowchart TD
    A[Action selected] --> G{Target found<br/>and corroborated?}
    G -- no --> R
    G -- yes --> P{Policy}
    P -- forbidden --> R
    P -- consequential --> Q[Ask the user] --> A
    P -- allowed --> L[Claim in the ledger] --> X[Run it]
    X --> E{Ran without error?}
    E -- no --> R
    E -- yes --> C{Postcondition holds?<br/>value set, address reached}
    C -- no --> R
    C -- yes --> T{Expected text on the page?}
    T -- no --> R
    T -- none given --> N{New error message?}
    N -- yes --> R
    N -- no --> S{Did the page change<br/>as intended?}
    S -- unclear --> M[Model judges, and must quote the page]
    M -- quote not on page --> R
    M -- confirmed --> D
    T -- yes --> D[Step verified, evidence stored]
    S -- yes --> D
    R{Recover} --> R1[Look again]
    R --> R2[Wait for the page]
    R --> R3[Dismiss an overlay]
    R --> R4[Scroll to it]
    R --> R5[Find it on a screenshot]
    R --> R6[Go back and retry]
    R --> R7[Plan again]
    R --> R8[Ask the user]
```

- An element is found by role and name, then a stable selector, then a scoped fresh lookup. A
  screenshot is used only when those fail. "Confident" means independent signals agree; a model's
  own confidence is never used.
- Each error kind has an ordered list of strategies. One is never tried twice for the same failure
  on the same step, and retries, re-plans, actions, model calls and time are all capped.
- **Actions with consequences are never retried automatically.** The action ledger records a claim
  before the action runs. If the process dies in between, the agent looks at the page to learn what
  happened and otherwise asks.
- A task is `completed` only when every step has stored evidence.

## State that lasts

| Data | Where | Notes |
| --- | --- | --- |
| Workflow checkpoint | Database | Contains page text and typed values, never secret values |
| Events | Database | Numbered per session without gaps. Frames and audio are never stored |
| Action claims, audit log | Database | One claim per action |
| Preferences, past tasks | Database | Past tasks hold your words and the plan, not page content |
| Browser sign-ins | Database, encrypted | Only when you name a profile |
| Secrets, uploaded files | Memory; `data/uploads` | Secrets vanish when the process stops |
| Session lease, event relay, rate counters | Redis | Can be lost without losing a task |

After a restart, a task gets a new browser. It returns to its last page and fills the form again.
Because the page is new, an earlier approval no longer applies and you are asked again.

## Running more than one API process

Processes that share a PostgreSQL database must also share Redis, and a load balancer must send a
session to the process that owns it. Another process answers that session's commands with 409 and
can only follow its events. If the owner dies, its lease expires after 30 seconds and any process
can take over from the checkpoint.

## Decisions

The reasoning behind the main choices is in [adr](adr).
