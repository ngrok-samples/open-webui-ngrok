# ngrok Remote Access for Open WebUI

Give your self-hosted [Open WebUI](https://openwebui.com) a permanent public HTTPS URL, so you can use it
from your phone or anywhere else. Install it as a function from the admin panel. There's no extra
container, no router changes and no VPN app on your devices. Prefer Docker Compose?
[Use the sidecar](#prefer-a-container-use-the-sidecar).

Get it from the [Open WebUI community site](https://openwebui.com/posts/0b1e6677-7a99-44c1-a393-ee234e0b0380).

Not an official Open WebUI project.

## What you get

- A URL on your ngrok account's free dev domain (`https://<name>.ngrok-free.dev`), which stays the same across
  restarts and upgrades.
- A URL that only opens once your instance has an admin account. You create the admin on `localhost`, so
  nobody else can claim a new instance through the public URL. If the instance ever loses its admin (for
  example, you reset its database), the URL closes again.
- Sign-in redirects and links that work out of the box: the function sets Open WebUI's `WEBUI_URL` to the
  public URL, unless you've already set your own.
- A notification in your admin inbox with the URL and anything you should check, such as OAuth redirect URLs.

## Install

You need Open WebUI 0.13.0 or later and a free [ngrok account](https://dashboard.ngrok.com/signup).

1. If this is a new instance, open it on the machine it runs on (`http://localhost:3000` for Docker,
   `http://localhost:8080` for `open-webui serve`) and create your admin account.
2. Add the function, either way:
   - On its [community page](https://openwebui.com/posts/0b1e6677-7a99-44c1-a393-ee234e0b0380), click
     **Get** and enter your instance's address.
   - Or go to **Admin Panel > Functions**, click **+ > Import from URL**, and paste the URL of
     [`ngrok_remote_access.py`](ngrok_remote_access.py).

   Open WebUI installs the `ngrok` Python package for you.
3. Open the function's **Valves** (the gear icon) and paste your
   [authtoken](https://dashboard.ngrok.com/get-started/your-authtoken). Leave the domain blank to use your
   dev domain.
4. Turn the function on.

Your public URL appears in your admin inbox and in Open WebUI's logs within a few seconds. On ngrok's free
plan, browsers see an ngrok warning page on their first visit (once every 7 days per device). Any
[paid plan](https://ngrok.com/pricing) removes it.

### Running Open WebUI in Docker?

Bind its port to `localhost`, so the only way in from outside is through ngrok:

```sh
docker run -d -p 127.0.0.1:3000:8080 -v open-webui:/app/backend/data \
  --name open-webui ghcr.io/open-webui/open-webui:main
```

To keep your authtoken out of Open WebUI's database, set `-e NGROK_AUTHTOKEN=<YOUR_AUTHTOKEN>` on the
container and leave the Valve blank.

## Prefer a container? Use the sidecar

If you run Open WebUI with Docker Compose and want everything in your compose file, or your install can't add
Python packages at runtime (for example with `OFFLINE_MODE`), run the ngrok sidecar next to Open WebUI instead
of the function. It's a small container, published as `ghcr.io/ngrok-samples/open-webui-ngrok`, that applies
the same admin-first rule using only Open WebUI's public API.

### New install

Download [sidecar/compose.yml](sidecar/compose.yml) and [sidecar/.env.example](sidecar/.env.example) into a
folder (or clone this repo and `cd sidecar`), then:

```sh
cp .env.example .env              # add your authtoken and domain
docker compose up -d
docker compose logs -f ngrok      # first run: create your admin at http://localhost:3000
```

### Already running Open WebUI in Compose?

Add this service to your compose file. Change `UPSTREAM` if your Open WebUI service isn't called `open-webui`:

```yaml
  ngrok:
    image: ghcr.io/ngrok-samples/open-webui-ngrok:0.1
    restart: unless-stopped
    depends_on: [open-webui]
    environment:
      NGROK_AUTHTOKEN: ${NGROK_AUTHTOKEN}
      NGROK_DOMAIN: ${NGROK_DOMAIN}
      UPSTREAM: http://open-webui:8080
```

Then point Open WebUI at the public URL. The sidecar can't change Open WebUI's settings, so do it yourself:
set **Admin Settings > General > WebUI URL** to `https://<YOUR_NGROK_DOMAIN>`. (The `WEBUI_URL` environment
variable only takes effect on an instance's first start.) Also bind Open WebUI's port to localhost
(`"127.0.0.1:3000:8080"`), so the only way in from outside is through ngrok.

### Settings

| Variable | What it does |
| --- | --- |
| `NGROK_AUTHTOKEN` | Required. Your ngrok authtoken. |
| `NGROK_DOMAIN` | Your dev domain or a custom domain. Use the same domain in `WEBUI_URL`. |
| `NGROK_TRAFFIC_POLICY_FILE` | Optional path to a Traffic Policy file, such as one from [policies/](policies/). |
| `UPSTREAM` | Open WebUI's address as the sidecar sees it. Defaults to `http://open-webui:8080`. |
| `LOCAL_URL` | Where you open Open WebUI on your machine, shown in messages. Defaults to `http://localhost:3000`. |

### Function or sidecar?

| | Function | Sidecar |
| --- | --- | --- |
| Install | Admin panel, no restart | A service in your compose file |
| Works with `OFFLINE_MODE` | No (needs `pip install ngrok`) | Yes |
| Sets `WEBUI_URL` for you | Yes | No, set it once yourself |
| URL and warnings in the admin inbox | Yes | No, they're in `docker compose logs ngrok` |
| Settings | Valves in the admin panel | Environment variables |

Use one or the other, not both with the same domain: they'd join the same pool and split visitors.

## Settings

| Valve | What it does |
| --- | --- |
| `NGROK_AUTHTOKEN` | Your ngrok authtoken. Blank uses the `NGROK_AUTHTOKEN` environment variable. |
| `NGROK_DOMAIN` | Blank uses your free dev domain. Set it to a [custom domain](https://ngrok.com/docs/universal-gateway/domains/) on a paid plan. |
| `TRAFFIC_POLICY` | Optional [Traffic Policy](https://ngrok.com/docs/traffic-policy/) in YAML. See [policies/](policies/). |
| `SET_WEBUI_URL` | On by default. Points `WEBUI_URL` at the public URL unless you've set a non-ngrok one yourself. |

Changes apply within a few seconds, without restarting Open WebUI.

## Secure your instance

The public URL leads to Open WebUI's login page, protected by your Open WebUI accounts. For extra
protection:

- Keep sign-up off (Open WebUI turns it off after the first admin). The function warns you if it's on.
- Add a Traffic Policy so only you reach the login page at all, with [OAuth](policies/oauth.yml) or, on a
  paid plan, an [IP allowlist](policies/ip-allowlist.yml).
- Keep Ollama and other model servers off the internet. Open WebUI talks to them on your machine; only Open
  WebUI needs a public URL.

If Open WebUI's login is turned off (`WEBUI_AUTH=False`), the function refuses to open a URL unless you add a
Traffic Policy that authenticates visitors.

## Sign in with Google, GitHub or Microsoft?

Add `https://<YOUR_NGROK_DOMAIN>/oauth/<provider>/login/callback` as an allowed redirect URL in your OAuth
app. The admin inbox notification lists the exact URL for each provider you've configured.

## Running several workers or replicas

Each Open WebUI worker or replica joins the same URL, and ngrok load-balances between them. A replica that
starts while the function is on joins automatically.

Pooling doesn't know which instance an endpoint belongs to, so give each separate Open WebUI instance its own
domain. Two instances that share an authtoken and a domain (a laptop and a home server, say) join one pool,
and visitors land on either one at random.

Each worker holds its own ngrok agent session. The free plan allows 3 at a time across your account, counting
the ngrok CLI and any other agents, so run at most 3 workers there, or fewer if other agents are running.

## Troubleshooting

- **"the ngrok Python package isn't installed"**: Open WebUI skips plugin installs when `OFFLINE_MODE` is on
  or `ENABLE_PIP_INSTALL_FRONTMATTER_REQUIREMENTS` is `false`. Run `pip install ngrok` in Open WebUI's
  environment and restart.
- **"no admin account"**: create the admin on `localhost`. The URL opens a few seconds later.
- **"limited to 3 simultaneous ngrok agent sessions"**: every Open WebUI worker uses one session, and so does
  each other ngrok agent on your account. Stop an agent, run fewer workers, or
  [upgrade](https://ngrok.com/pricing).
- **"ERR_NGROK_2263" (paid traffic policy features)**: your Traffic Policy uses an action your ngrok plan
  doesn't include, such as `restrict-ips`. The URL stays closed until you change the policy or
  [upgrade](https://ngrok.com/pricing).
- **The URL works but sign-in redirects to the wrong address**: you've set your own `WEBUI_URL`. Change it in
  **Admin Settings > General**.

## Development

The end-to-end tests run a real Open WebUI container and a real ngrok endpoint on your dev domain:

```sh
test/e2e.sh                                                    # all scenarios, Open WebUI v0.14.0
IMAGE=ghcr.io/open-webui/open-webui:v0.13.5 test/e2e.sh fresh  # one scenario, another version
```

```sh
test/sidecar-e2e.sh                                            # the sidecar, built from sidecar/
```

They need Docker and `NGROK_AUTHTOKEN` (or the ngrok CLI's config). Each scenario removes its container
when it finishes. Pushing a `v*` tag publishes the sidecar image to `ghcr.io/ngrok-samples/open-webui-ngrok`.

## License

MIT
