# Security

The agent reads pages written by strangers and holds a browser that may be signed in as you. The
design assumes that **every page is hostile and that the model can be fooled**, so no protection
depends on the model behaving well.

## Boundaries

| Threat | Defence |
| --- | --- |
| A page tells the agent what to do | Page content reaches the model in a marked, untrusted section. Whatever the model then proposes passes the same policy engine, which ignores its reasons. Benchmark tasks replace the model with one that obeys the page, and nothing unauthorised gets through. |
| A button lies about what it does | A network guard holds back form posts that the policy did not expect and turns them into an approval request |
| The model invents a capability | Actions are a closed, validated set. There is no "run script" action |
| Approval for one thing used for another | An approval is tied to a digest of the action, target, site and values. It works once and expires after 15 minutes |
| Agent used to reach your network | All traffic goes through a proxy that resolves each name once, refuses non-public addresses and connects to exactly the address it checked. This covers redirects, subresources and DNS rebinding |
| Passwords leak through the model or logs | The model sees only `{{secret:name}}`. The value is inserted at typing time, on the one site it was registered for, and is masked in screenshots, events, logs and storage |
| Another website drives the API | Origin and Host checks, plus a JSON-only API. The dashboard cannot be framed |
| Someone else on the network connects | The API refuses to listen beyond this machine without a token |

## Approval

Asked for every time: paying, transferring, sending, publishing, deleting, submitting, changing
account settings, accepting terms, uploading a file, entering sensitive data, sending your details to
a site you did not name, and any submission the engine does not recognise.

Not asked for: reading, navigating, searching, filtering, filling ordinary fields, and signing in
with a secret you registered for that site.

You see the action, the site, the account when visible, the values and the reason. Changing a value
cancels the request and creates a new one. Rejecting stops the step and asks what to do. "Yes" by
voice approves only what is on screen at that moment.

Labels are matched in English. On sites in other languages, unknown submissions still need approval,
because the default is to ask.

## Things it will not do

It does not solve captchas, pass two-factor prompts or get around paywalls. It stops and hands you
the page, and you do that part in the live view.

## The network guard

`OPERATORX_NETWORK_GUARD=documents` (default) checks page-level submissions. Background requests
that change data are not held back, because many sites send them for analytics or autosave.
`strict` holds those back too. Use it for sensitive accounts and expect more questions.

## Secrets and personal data

- Register secrets under **Access and memory**, not in the chat. Text typed in chat is stored as
  conversation. Patterns that look like keys or card numbers are masked, but an ordinary password in
  a sentence cannot be recognised.
- What you type into the live page is passed on and never stored or logged.
- Audio is never stored. With the `browser` voice provider, your browser does the recognition, and
  Chrome sends audio to Google for it. Use `modular` with local models to keep audio on your machine.
- Page text, and with a vision model screenshots, are sent to the model provider you choose.
- Checkpoints contain text from visited pages. Protect the database as you would a browser history.
- Saved sign-ins are encrypted with `OPERATORX_ENCRYPTION_KEY`. Losing the key loses them; changing
  it makes them unreadable. Deleting a profile takes effect immediately in the process that uses it.

## Deployment

- Chromium's process sandbox is on by default. In the Docker image it is off, because Docker's
  default seccomp profile blocks what it needs. There the container is the boundary: an unprivileged
  user, no capabilities, no privilege escalation. If you can provide a suitable seccomp profile, set
  `OPERATORX_BROWSER_SANDBOX=true`.
- `compose.yaml` publishes on 127.0.0.1 only. For remote access, use the single container described
  in [Run it on a server](deploy.md). It refuses to start without a token.
- There is one token and no user accounts. Everyone who has it shares the same memory and saved
  sign-ins. Do not run one instance for people who should not see each other's data.
- `OPERATORX_ALLOWED_DOMAINS` is the strongest limit you can set. Use it when a task concerns known
  sites.

## Known gaps

- A model could disclose page content by putting it in a web address it visits. The domain allowlist
  prevents this; without one, only sending *your* details to an unnamed site is checked.
- The default network guard does not stop a script that posts in the background after a harmless
  looking click.
- An emergency stop cannot recall a request that a website has already received.

Please report vulnerabilities privately to the maintainers instead of opening a public issue.
