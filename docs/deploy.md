# Run it on a server

Whoever holds the access token controls a browser that can sign in as you. Run one private instance
for yourself. Do not offer it to the public.

## From your own computer, free

A Cloudflare quick tunnel gives the copy on your computer a public HTTPS address. It needs no account,
and a model in Ollama keeps working. The address changes on every start and stops with the program.

Install the tunnel program. This is the Windows command; other systems are in
[Cloudflare's guide](https://developers.cloudflare.com/tunnel/downloads/).

```bash
winget install --id Cloudflare.cloudflared --exact
```

Build the dashboard into `apps/web/out` once, with `OPERATORX_EXPORT=1` and an empty
`NEXT_PUBLIC_API_URL` set for `npm --prefix apps/web run build`. Then start both:

```bash
uv run python infra/share.py
```

It prints the address and creates an access token in `data/share-token.txt`. Everyone with the address
sees the sign-in page, and only the token opens the rest. Delete the file and restart to change the
token. The browser runs on your computer, so stop the program when you do not need it.

## In a container

`infra/single.Dockerfile` puts the dashboard and the API in one container on port 8000. It needs a
host that runs containers, 1 GB of memory and HTTPS in front. With one ordinary page open it used about
350 MB on Windows, so 512 MB can work for light pages. The image itself has not been built yet.

| Setting | Value |
| --- | --- |
| `OPERATORX_API_TOKEN` | A long random value. The container refuses to start without it |
| `OPERATORX_PUBLIC_URL` | The address you open, such as `https://agent.example.com` |
| `OPERATORX_MODEL_DEFAULT` | A hosted model and its key. Without one it follows only [direct steps](../examples/tasks.md) |
| `OPERATORX_ALLOWED_DOMAINS` | Recommended. The only sites it may open |

A model in Ollama on your own computer is not reachable from a server.

Tasks and history are kept in `/data`. Without a volume there, they are lost on every deployment. The
process runs as user 10001, which must be able to write to it. For a longer-lived instance, use
PostgreSQL through `OPERATORX_DATABASE_URL`.

## Railway

Your account needs an active plan. Railway bills for what you use.

```bash
railway login
railway init --name operatorx
railway add --service operatorx
railway domain --service operatorx --port 8000
```

Set these variables on the service before the first deployment.

```text
PORT=8000
RAILWAY_DOCKERFILE_PATH=infra/single.Dockerfile
OPERATORX_API_TOKEN=<long random value>
OPERATORX_PUBLIC_URL=https://<the domain from the last command>
```

Then upload and build:

```bash
railway up --service operatorx
```

Open the address, enter the token and try `Go to https://example.com; read the page`.
