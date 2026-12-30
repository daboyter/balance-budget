# Running Balance on a server

You only need this to use Balance from phones, or from more than one computer. It means looking after an always-on machine, its updates and its backups. For one person on one computer, `start.py` is simpler and safer.

I run mine in Docker on a small Linux box at home, reachable only over [Tailscale](https://tailscale.com), a private network between your own devices.

**Don't put Balance on the open internet**, and don't forward a port to it on your router. It has a sign-in with a lockout, but it's built for a private network.

These are the bones of it. They're a starting point rather than something I've tested on your machine:

```bash
docker build -t balance app
mkdir -p ~/balance-data
cp app/family.toml ~/balance-data/family.toml      # then edit it: the payday can't change later
docker run -d --name balance --restart unless-stopped -p 127.0.0.1:8150:8150 -v ~/balance-data:/data balance
docker exec -it balance python3 manage.py add-user sam "Sam"
docker exec balance python3 manage.py set-start 2027-01-08 1250.00
tailscale serve --bg 8150
```

- `-p 127.0.0.1:8150:8150` matters. It keeps the port on the server itself, so the only way in is through Tailscale's HTTPS address. A plain `-p 8150:8150` would open it to your whole network.
- Signing in needs HTTPS (`tailscale serve` provides it). Over plain http the browser won't keep the sign-in cookie, on purpose.
- `set-start` is the first payday you want to count from and what was in checking that morning.
- Limit who can reach it in Tailscale's access controls, not just who has a password.
- Back up every night from cron: `docker exec balance python3 backup.py`. Copies go to `~/balance-data/backups`; send them to another machine too.
- On an iPhone, open the address in Safari and use Share, Add to Home Screen. It then opens like an app.
