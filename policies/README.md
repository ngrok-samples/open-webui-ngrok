# Traffic Policy examples

Paste one of these into the function's `TRAFFIC_POLICY` Valve, after replacing the `<PLACEHOLDERS>`.

- [oauth.yml](oauth.yml) puts Google sign-in in front of Open WebUI, so only the emails you list reach the
  login page.
- [ip-allowlist.yml](ip-allowlist.yml) lets in only the IP addresses you list.

See the [Traffic Policy docs](https://ngrok.com/docs/traffic-policy/) for other actions, and
[pricing](https://ngrok.com/pricing) for what your plan includes.
