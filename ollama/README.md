# Reach Ollama from anywhere with ngrok

Open WebUI is often on one machine while your models run on another, like a laptop that talks to a GPU box
at home. This folder puts [Ollama](https://ollama.com) behind an ngrok URL that only answers requests carrying
your API key, so Open WebUI (or any OpenAI-compatible tool) can use your models from wherever it runs,
without opening a port on your network.

Ollama has no authentication of its own, so ngrok checks the key before a request reaches it. Anyone without
the key gets a `401` from ngrok and never touches your GPU.

## Before you start

You need an [ngrok account](https://dashboard.ngrok.com/signup) and an API key for clients to send. Generate
the key with:

```sh
openssl rand -hex 32
```

On the free plan, your account has one dev domain (`https://<name>.ngrok-free.dev`), so it can serve Ollama
or [Open WebUI](../README.md), not both at once. That's fine if Open WebUI runs somewhere with its own address,
like a VPS. To put both online through ngrok, use a [paid plan](https://ngrok.com/pricing) and give Ollama its
own domain with `NGROK_URL`.

## Option 1: Ollama is already installed

1. Copy [policy.yml](policy.yml) and replace `<YOUR_API_KEY>` with your key.
2. Start the endpoint:

   ```sh
   ngrok http 11434 --traffic-policy-file policy.yml
   ```

ngrok prints your URL. The policy also rewrites the `Host` header to `localhost:11434`, because Ollama
refuses requests addressed to any other host.

## Option 2: Docker Compose

Download [compose.yml](compose.yml), [policy.yml](policy.yml) and [.env.example](.env.example) into one
folder, copy `.env.example` to `.env`, and fill in `NGROK_AUTHTOKEN` and `OLLAMA_API_KEY`. Then:

```sh
docker compose up -d
docker compose logs ngrok | grep url=          # your URL
docker compose exec ollama ollama pull llama3.2
```

For NVIDIA GPUs, uncomment the `deploy` section in `compose.yml`.

## Connect Open WebUI

In Open WebUI, open **Admin Settings > Connections**. Under **Ollama API**, add a connection with your ngrok
URL, choose **Bearer** auth, and paste your key. Your models show up in the model picker.

## Use it from other tools

Ollama also speaks the OpenAI API, so most AI tools that take a base URL and an API key work too. Use
`https://<YOUR_NGROK_DOMAIN>/v1` as the base URL and your key as the API key:

```sh
curl https://<YOUR_NGROK_DOMAIN>/v1/chat/completions \
  -H "Authorization: Bearer <YOUR_API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"model": "llama3.2", "messages": [{"role": "user", "content": "Hello!"}]}'
```

## Keep it secure

- Treat the key like a password. Anyone who has it can use your models, and pull or delete them through
  Ollama's API.
- To rotate the key, change it in `policy.yml` (or `.env`), restart ngrok, and update your clients.
- Keep Ollama's own port off the internet. Only the ngrok URL should be reachable from outside.

## Troubleshooting

- **`401 Missing or wrong API key`**: the client isn't sending `Authorization: Bearer <YOUR_API_KEY>`, or the
  key doesn't match `policy.yml`.
- **`403` from Ollama**: the `Host` header wasn't rewritten. Check that ngrok started with `policy.yml`.
- **"endpoint is already online"**: your dev domain is serving something else, such as Open WebUI. See
  [Before you start](#before-you-start).
