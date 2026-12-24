# Example tasks

Start the practice websites with `uv run operatorx-sites`, and let the agent reach them by starting
the API with `OPERATORX_PRIVATE_HOSTS=127.0.0.1:8100`. Nothing on them is real, so they are a safe
place to try payments and deletions.

## Without a language model

The built-in rules engine follows direct steps separated by semicolons. Put exact values in quotes.

| Say or type | What to notice |
| --- | --- |
| `Go to http://127.0.0.1:8100/jobs; read the page` | Plan, live view, evidence for each step |
| `Go to http://127.0.0.1:8100/contact; fill "sam@example.com" into "Recipient"; fill "Lunch" into "Subject"; click "Send message" and expect "Message sent"` | It stops and asks before sending |
| While it asks: `Actually, change "Recipient" to "kim@example.com"` | A new approval with the new value |
| While it asks: `no` | It does not send, and asks what to do instead |
| While it works: `pause`, then click into the page yourself, then `resume` | It looks at the page again before going on |
| Add a secret `demo` for `127.0.0.1`, then `Go to http://127.0.0.1:8100/login; fill "demo-user" into "Username"; fill "{{secret:demo}}" into "Password"; click "Sign in"` | The value never appears anywhere |

## With a language model

Set `OPERATORX_MODEL_DEFAULT` and describe the result you want:

- "On the practice shop at http://127.0.0.1:8100/shop, find the cheapest item and tell me its price."
- "Apply for the AI Engineer job on http://127.0.0.1:8100 as Ada Lovelace, ada@example.com. Show me
  the form before you send it."
- "Compare the first three job listings and read me the differences."

More goals, with the exact outcome each must have, are in
[tasks.py](../benchmarks/operatorx_bench/tasks.py).
