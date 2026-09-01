# Password-protected map on Railway

Serves `site/index.html` (the Greenwich Village GOTV map) behind a username + password,
using Caddy. The password is set as a Railway variable — nothing secret lives in these files.

## What's here
- `Dockerfile` — builds a tiny Caddy image with the site baked in
- `Caddyfile` — serves `/site`, gates everything behind basic auth, adds `noindex`
- `entrypoint.sh` — hashes your password at startup (so you never handle a hash)
- `site/index.html` — the self-contained map (regenerate by copying `gotv_map_share.html` here)
- `site/robots.txt` — asks crawlers to stay out

## Deploy (Railway CLI — no git repo needed)

1. Install the CLI if you don't have it: `brew install railway` (or `npm i -g @railway/cli`)
2. Log in (opens a browser):
   ```
   ! railway login
   ```
3. From this folder, create a project and deploy:
   ```
   cd deploy
   railway init          # name it e.g. "gv-map"
   railway up            # builds the Dockerfile and deploys
   ```
   The first boot will intentionally fail until you set a password (next step).
4. Set the password (this triggers a redeploy):
   ```
   railway variables --set "AUTH_USER=team" --set "AUTH_PASSWORD=pick-a-strong-one"
   ```
   (Or set the same two variables in the Railway dashboard → your service → Variables.)
5. Give it a public URL:
   ```
   railway domain
   ```

Share that URL plus the username (`team`) and password. Viewers get a browser
login prompt; everything past it is HTTPS (Railway terminates TLS at its edge).

## Update the map later
Copy the newest bundle in and redeploy:
```
cp ../gotv_map_share.html site/index.html
railway up
```

## Take it down
```
railway down          # stops this deployment
```
Or delete the service from the Railway dashboard when the review is over.
