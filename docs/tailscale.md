# Tailscale: use your LAN IPs from anywhere

With `TAILSCALE=yes`, nebula joins the server to your tailnet. **Subnet routing is opt-in.** Set
`TS_ADVERTISE_ROUTES="auto"` (it detects the subnet, e.g. `192.168.1.0/24`) or say yes in the wizard,
and the server becomes a **subnet router** for its LAN. From your phone or laptop on the tailnet you then use
the same addresses as at home:

- `http://192.168.1.50:3000` for Homepage. Every Homepage link already uses the LAN IP.
- `\\<NAS IP>\<share>` for the NAS.
- Anything else on the LAN, even devices that can't run Tailscale (printers, cameras, the router).

LAN devices see this traffic coming from the server's LAN IP (Tailscale's default SNAT), so they need no
changes.

**Only one machine per LAN needs to do this.** On the home LAN nova already advertises the subnet, so
leave it off for test servers there. They still get LAN IPs over Tailscale through nova. Turn it on for a
server that sits on a LAN nothing else advertises. Setting it back to blank and re-running
`nebula deploy --only tailscale` withdraws the route.

## Web addresses (`*.<name>.netecho.ca`) and Tailscale

The Cloudflare record for `home.<name>.netecho.ca` and the other app addresses points at the
server's **LAN IP**:

| Where you are | Works? |
|---|---|
| At home, any device (no Tailscale needed) | ✓ |
| Away, on Tailscale, and some device routes that LAN (this server's subnet router option, or nova at home) | ✓ |
| Away, on Tailscale, and nothing routes that LAN | ✗ – nebula warns about this |

So on a friend's server, turn on the subnet router option for their LAN (and approve the route);
at home nova already routes the LAN. `CLOUDFLARE_DNS_TARGET=tailscale` points the record at the
server's Tailscale IP instead (tailnet devices only), or give a fixed IP. Re-running
`nebula deploy` updates the record if the result changes.

Some routers block public names that point at private addresses ("DNS rebinding protection",
on by default in OPNsense). If `home.<name>.netecho.ca` doesn't resolve at home, allow the domain
there; `nebula doctor` points this out.

## 1. Get the route approved

Tailscale ignores an advertised route until it's approved. Pick one way:

| Option | Set in nebula.conf | Notes |
|---|---|---|
| **A. Click once** | nothing | Admin console → Machines → the server → ⋯ → *Edit route settings* → enable the subnet. You do this once per server. |
| **B. API token** | `TS_API_KEY="tskey-api-…"` | Create one under Settings → Keys → *Generate access token*. nebula approves the route right after joining. API tokens expire within 90 days, so this mostly helps when building servers. |
| **C. Auto-approver** (recommended for repeat builds) | `TS_TAGS="tag:nebula"` and a **tagged** `TS_AUTHKEY` | Add the policy below once. Every nebula server's routes are then approved automatically, with no expiring token kept on the servers. |

Policy for option C, under Access controls in the admin console:

```jsonc
{
  "tagOwners": {
    "tag:nebula": ["autogroup:admin"]
  },
  "autoApprovers": {
    "routes": {
      "192.168.1.0/24": ["tag:nebula"]
    },
    "exitNode": ["tag:nebula"]
  }
}
```

Merge these keys into your existing policy; don't replace it. Then create the auth key under Settings → Keys →
*Generate auth key*. Make it **Reusable** if you'll use it for several servers, and set Tags to `tag:nebula`.
Tagged machines don't expire.

## 2. Let your devices use the route

| Device | Setting |
|---|---|
| iOS, Android, macOS, Windows | On by default. Check that "Use Tailscale subnets" is enabled in the app. |
| Linux | Run `sudo tailscale set --accept-routes` once. |

## 3. Check it

On the server:

```bash
nebula status                         # Tailscale section
tailscale status --json | grep -A3 PrimaryRoutes
```

From a phone on mobile data, with Wi-Fi off and Tailscale on, open `http://<server LAN IP>:3000`.

## Things to know

- **At home**, on the same LAN, phones, Macs and Windows keep reaching LAN devices directly. On a Linux laptop
  at home, `--accept-routes` can route LAN traffic through the tunnel. It still works, it's just slower. Turn
  it off at home if you notice.
- **Overlapping subnets.** If the network you're visiting also uses `192.168.1.0/24` (a common default), its
  addresses collide with your home routes. Consider giving your home LAN a less common range, such as
  `192.168.37.0/24`, on the router.
- **Two routers on the same LAN.** If you do enable it on a second machine, Tailscale picks one as primary
  and the other becomes a failover. That's harmless, but not needed for testing. Every nebula server runs
  with `--accept-routes=false`, so a test server never sends its own LAN traffic through nova's route.
- **Exit node.** `TS_EXIT_NODE=yes` additionally lets devices send all their internet traffic through home.
