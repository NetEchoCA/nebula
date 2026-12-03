---
name: buyers-guide
description: Make a fresh "Home Server Buyer's Guide" page for someone who wants a nebula server – four complete systems priced live at stores that ship to Canada, a drive price list with shipping and duties, battery-backup (UPS) options with runtimes, the running costs (the cheapest Usenet providers compared, NZBGeek lifetime, Plex vs Jellyfin with Plex's prices) and an order form that adds everything up with the province's sales tax, published as a private Artifact in the retro computer-catalogue look. Use when the owner asks for a buyer's guide, a parts list, "price out a server for <name>", or to refresh an existing guide's prices.
---

# Home Server Buyer's Guide

Produces one self-contained page for one person (the "recipient"), built from
[`template.html`](template.html). The template holds the whole design; a guide is made by
replacing **only** its `<script type="application/json" id="guide">` block and its `<title>`.
Read the comments at the top of that block and the sample data before filling it in: every field
the page uses is there.

## 1. What to find out first

From the owner's message, or one short question if it's missing:
- the recipient's first name (shown on the page; leave `recipient` empty for a generic guide –
  it then reads "priced in Canada" and the title is "Home Server Buyer's Guide") and the **province** they're in (shipping and
  in-store pickup depend on it). Never ask for or use a street address or postal code.
- anything that changes the builds: how much they want to store, how many people watch at once,
  a budget, hardware they already own. Without answers, use the four standard tiers below.

## 2. Research prices – in Chrome

Load the `anthropic-skills:chrome-browser` skill and do the price research in the owner's Chrome
with Claude in Chrome: store sites (Amazon, Best Buy, Newegg, Canada Computers, Memory Express,
B&H…) refuse automated fetches, and Chrome reads them like a person browsing. Open every product
page you list; a search-results snippet is not a price.

- **Never solve or click through a CAPTCHA, "are you human" check or bot wall.** If a store shows
  one, ask the owner to clear it in that Chrome tab (or skip that store), then carry on.
- Don't sign in, don't check out, never enter the recipient's address. Shipping cost comes from
  the store's shipping-policy page, the product page's delivery estimate, or the cart's shipping
  estimator. An estimator that needs a postal code gets a public one in the recipient's province
  (a legislature or city hall, e.g. Queen's Park M7A 1A2 for Ontario) – adding items to the cart
  for this is fine; empty the cart afterwards and confirm it's empty. Decline optional cookies.
- The Chrome extension blocks script results that look like cart or cookie data: read a cart
  estimate from the page itself (the estimator's text), not from the store's cart API.
- Read prices from the page's structured data where it has it – `application/ld+json` offers on
  Canada Computers and Best Buy, `#corePrice_feature_div .a-offscreen` and the merchant-info block
  on Amazon (note the seller: "Amazon.ca" or a marketplace name), Shopify stores' `/products/<handle>.js`
  (ServerPartDeals shows Canadian dollars at its own rate; use the price it charges).
- **Stores:** Canadian stores first – Canada Computers, Memory Express, Amazon.ca, Best Buy,
  Newegg.ca, Staples, Visions. **US stores are fine when they ship to Canada** (Amazon.com
  international, B&H, Newegg.com, ServerPartDeals, goHardDrive): convert at the day's Bank of
  Canada USD rate, and put shipping **plus duties/brokerage** in `ship` (prefer "duties prepaid"
  / DDP; if a store bills duties at the door, estimate them – GST/HST is not a duty – and say so
  in `note`). Skip any US listing that doesn't ship to Canada.
- For every item record: price (CAD), `ship` (0 = free, after any free-shipping threshold the
  system's order would reach), store, product URL, stock/pickup note. **Every part, drive row,
  upgrade option, UPS and subscription plan needs `url` pointing at the exact listing that was
  priced** (not a search or category page): the order form links each picked line and builds a
  shopping list grouped by store from them, so the reader can buy the same deal. Prefer in-stock listings;
  a marketplace seller is OK if rated well, say so in `note`.

## 3. The four systems

Keep the catalogue's four tiers unless the recipient's needs call for something else:

| No. | Title | What it is |
|---|---|---|
| NL-1 | The Compact | cheapest all-in-one 2-bay NAS that takes an SSD for the OS (e.g. UGREEN DXP2800) |
| NL-2 | The Split | refurbished Intel mini PC (8th gen or newer, 16 GB) + a cheap 2-bay NAS that shares its drives over the network |
| NL-3 | The Four-Bay ★ | 4-bay NAS with an Intel CPU, the recommended pick |
| NL-4 | The Custom Build | Intel desktop parts in an 8-bay case (e.g. Fractal Define R5 / Node 804) |

Hardware rules: Intel CPUs with built-in graphics (never an "F" model) so video can be converted
smoothly; at least 8 GB memory (16+ for NL-2 and NL-4); an SSD for the OS where the box needs one;
2.5 Gb networking where it's cheap. Drives: 2 per 2-bay system, 4 for NL-3 and NL-4 (usable space
is computed by the page: 2 drives mirror each other, 4 drives survive one failure).
`drives` on a system picks the drive set with that count from every `driveKinds` entry.
`driveCounts` lists the counts the order form offers for it (e.g. `[4, 6, 8]` for the 8-bay
build); a `later` item with `neededAbove: 4` (the extra drive card) is added to the form's total
when more drives than that are picked. The form's drive menu lists every `driveList.rows` entry, so
each row needs `each`, `ship` (per drive) and, where shipping per drive depends on how many are
ordered, `shipBy: {"2": …, "4": …}`.

## 3b. Upgrades for every system (memory and NVMe)

Every system lists its upgrade paths in `upgrades` – one group per kind (usually "Memory" and
"Fast storage"), each with `now` (what's installed and the limit, e.g. "8 GB in one of two
slots; up to 64 GB"), `keepLabel` (the as-listed button, e.g. "8 GB") and `options`. Each option:
`label` (button text, e.g. "+16 GB"), `result` ("24 GB"), `name`, `price`, `ship`, `store`,
`url`, `note`; an option that swaps out one of the system's listed parts sets `replaces` (that
part's exact `name`) and `replacesPrice`, and the order form takes the old part off the bill.

- Confirm slots and limits on the maker's spec page or the listing (memory type, slot count,
  maximum; how many M.2 slots and which are already used), e.g. the ASUS board's techspec page.
  A box that can't be upgraded gets `noUpgrades: "<why>"` instead, or a line in `limits` when it's
  half of a two-box system.
- Memory: the right type (DDR4/DDR5, laptop SO-DIMM or desktop DIMM) from a brand with a lifetime
  warranty (Corsair, Crucial, Kingston, TEAMGROUP…), cheapest in stock, sold by Amazon.ca or the
  store itself where possible. Offer adding a stick to a free slot and going to the maximum.
- NVMe: M.2 2280 drives at 1 TB and 2 TB (TLC preferred), and a mirrored pair where there are two
  free slots. Say what the space is for in plain words ("room for the apps, photo thumbnails and
  a fast cache").
- Memory prices swing a lot (in Dec. 2026 a 16 GB DDR5 laptop stick cost ~$350), so the systems
  keep their included memory and the upgrades show the cost of more.

## 4. Storage: price per drive, shipping included

- Canada Computers and Memory Express are often sold out online or behind a bot check that clears
  by itself after a few seconds (wait, don't click it); Amazon.ca usually has the same NAS boxes.
- Price new NAS drives (Seagate IronWolf, Toshiba N300, WD Red Plus/Pro) at several sizes
  (8 to 24 TB) and recertified enterprise drives (ServerPartDeals, goHardDrive, Amazon renewed
  with a warranty). Every drive you checked goes into `driveList.rows` with its delivered cost –
  the page sorts by delivered price per TB and marks the cheapest overall and the best new drive.
- `driveKinds` holds the switch at the top: normally "new" and "recertified", each with the best
  delivered-per-TB pick for a 2-drive and a 4-drive set (`shipEach` per drive). Set `used: true`
  on the rows the systems use.
- `driveList.shipping`: one short note per store you used about shipping to Canada (free-shipping
  threshold, delivery time, duties prepaid, in-store pickup).
- A US order shipped duties-and-tax prepaid (DDP) has HST inside its shipping charge. Put
  `shipEach` = (DDP shipping − HST on the drives) ÷ drive count, and leave `taxIncluded` off, so
  the drive table compares pre-tax prices and the order form adds the HST once. Quote the real DDP
  figure in `driveList.shipping`. The shipping per drive differs for 2 and 4 drives – quote both.

## 5. Battery backup (UPS)

The UPS must have a **USB data port** (nebula's UPS step uses it to shut the server down safely):
APC Back-UPS / Back-UPS Pro, CyberPower CP… / EC… with USB, Eaton 3S/5S. Line-interactive with
AVR is preferred; pure sine wave only matters for some power supplies.

- Compare by **battery size, not VA**: at a home server's 25–50 W the runtime depends on the
  battery (12 V × Ah, and how many), and a "950 VA" box with one 7 Ah battery lasts no longer than a
  600 VA one. Read each candidate's battery size and topology on the maker's spec page.
- Search every store, not just Amazon: Best Buy sells CyberPower's Canada-only "-FC" models
  (SX…U-FC, LE…DG-FC, LX…GU3-FC, GX…U-FC), often the best deals, plus Canada Computers, Staples and
  Walmart. Compare at least 8 models across APC, CyberPower and Eaton.
- Give 4 options from cheapest to longest runtime: the cheapest suitable one, the best runtime per
  dollar (`badge: "Best value"`), the popular mid-price pick if people commonly buy it, and the
  longest runtime under ~$300 (`badge: "Longest runtime"`). Name the ones checked and left out,
  with the reason, in `ups.fine`.
- `runtime` is minutes per system id. CyberPower's product pages have a Runtime tab with "View
  Table" (minutes at 50, 100, 200 W…) – click the tab and the "View Table" control (scripted clicks
  don't open them); a "-FC" page that hides it shares the chart of its US model (SX950U-FC → SX950U).
  APC's pages don't publish one. Charts start at 50 W, above these
  systems' loads, so scale the 50 W figure conservatively: runtime ≈ min50 × 50 ÷ (load + 10),
  where load = the system's idle watts + about 10 W for the modem/router; round down and say so
  in `ups.fine`. A UPS without a chart: use the curve of a model with the same battery (e.g. the
  APC BE600M1 and the CyberPower EC850LCD both use one 12 V 7 Ah battery) and say "estimated".
- Prices and shipping exactly as for parts. The page lets the reader add any UPS to every total.

## 6. Running costs: Usenet, indexer, Plex vs Jellyfin (`services`)

These are the subscriptions the household pays after the hardware. Check them in Chrome like the
parts, on the services' own pricing pages, as a visitor from Canada (no sign-in):

- **Usenet providers – shop around, never quote one provider's list price.** Price the unlimited
  plans of at least 8 providers on their own pricing pages and put every plan in `usenet.plans`
  with `provider`, `url`, `term`, `months`, `price`, `currency`, `cad` and a `note` (speed or
  data cap, VPN, included backup block). Start with Frugal Usenet, Usenet.Farm, NewsDemon,
  Tweaknews (/en/usenet-plans), UsenetExpress (/plans), UsenetServer (/pricing/), Eweka
  (/en/pricing) and Newshosting (terms in the dropdowns on /signup/); add any other well-reviewed
  provider you find. Check each site's banner for a current coupon or sale and enter it as its
  own plan with `promo: true` and the regular price as another plan, since a sale price only
  covers the first term. Leave out block (pay-per-GB) accounts and web-only services. Mark the
  cheapest per year **at its regular price** `pick: true`; the page sorts the table by cost per
  year and the order form lists every plan. As of Dec. 2026: Frugal Usenet US$60/yr (with a
  Blocknews block) was the best regular price; Newshosting US$155.40/yr the most expensive.
- **NZBGeek** (nzbgeek.info): the **lifetime** membership price (`pick: true`), plus the yearly
  price as the fallback. Lifetime is only sold some of the time – if it isn't on sale today, say so
  in `notes` and pick the yearly option.
- **Plex** (plex.tv/plans, which shows Canadian prices to a Canadian visitor; click each billing
  toggle to read its price): every paid option it offers today – Plex Pass monthly, yearly,
  multi-year and lifetime, and the Remote Watch Pass (monthly and yearly). `months`: 1, 12, 60 for
  5 years, `null` for lifetime – the form charges a multi-year plan in full in year one – with what each one adds in
  `what` (plain words: "watch away from home", "smooth playback using the graphics chip",
  "downloads to your phone"). Mark the best deal for a household that keeps it for years.
- **Jellyfin** is free; keep the `compare` rows current with what each one actually requires
  today (check Plex's page for what's free vs paid; remote streaming rules have changed before).
- `verdict`: one or two sentences for *this* household (e.g. lots of family members on smart TVs →
  Plex; just one or two people, no wish to pay → Jellyfin). nebula sets up either.
- Convert every non-CAD price to `cad` at the same day's Bank of Canada rates as the parts (`fx.usd`, and `fx.eur` for euro prices: valet series FXUSDCAD and FXEURCAD). The page adds
  up year one and the following years itself.

## 7. Sales tax and the "Your total" order form

The page ends with an order form: the reader picks a system, drives, a battery backup (or none),
a Newshosting plan, the NZBGeek option and Jellyfin or a Plex plan, and sees the system delivered
with tax, subscriptions for year one, each year after, and everything for the first year. The page
does the arithmetic; the data has to say what is taxed.

- `tax`: the recipient's province – `region`, `name` (e.g. "HST", or "GST + PST"), `rate` for
  parts and shipping (the combined rate: HST 13 % ON, 15 % NS/NB/NL/PE; GST 5 % + PST 7 % BC/MB,
  6 % SK; GST + QST 14.975 % QC; GST only 5 % AB and the territories – check the current rates on
  canada.ca or the province's site), `servicesRate` for the subscriptions, and a one-line `note`
  saying what's taxed.
- Shipping is taxed along with the goods. Mark `taxIncluded: true` on a part, drive set or UPS
  whose price already includes Canadian tax (typically US orders shipped "duties prepaid"/DDP –
  confirm on the store's page that taxes are in the prepaid amount; if only duties are, leave it
  false).
- Subscriptions: a foreign service that sells to Canadians is supposed to charge GST/HST (and QST,
  plus PST in BC/SK/MB for some digital services). Check each service's checkout or tax/FAQ page as a
  visitor; if it doesn't charge Canadian tax, set `taxFree: true` on that plan and say so in
  `tax.note`. If unsure, keep it taxed – the total errs high, not low.
- Billing terms: `months` on every Usenet plan (1, 3, 12), NZBGeek option and Plex price
  (`null` = paid once). The form turns each into a yearly cost.

## 8. Writing rules

- **Never mention who made the guide**: no "NetEcho", no owner name, no "I", "me", "my server",
  no signature. Neutral voice ("your server", "is set up for you").
- **No app or software names outside the running-costs part** – readers don't know them. The
  `services` block is the one exception: it names Newshosting, NZBGeek, Usenet, Plex and Jellyfin
  because those are what people pay for and choose between, and it explains each in plain words.
  Everywhere else, describe what it does instead:
  not Plex/Jellyfin/Emby → "your movies and shows on every TV and phone"; not Sonarr/Radarr/
  Lidarr/Prowlarr/qBittorrent/SABnzbd/Bazarr → "new episodes and films found and downloaded for
  you"; not Immich → "a private backup of everyone's phone photos"; not Tailscale → "safe access
  from anywhere"; not TrueNAS/Debian/Docker/ntfy/restic → "storage software", "alerts", "backups".
  Hardware model names are fine.
- Short, plain sentences. Tips say what the extra money buys; "Keep in mind" lists real downsides.
- Before publishing, check the guide's data for banned words. This looks at everything except
  `services` (and not the page's script, whose loop variable `i` would match), then checks
  `services` for the writer-related words only; it also proves the JSON parses:
  ```bash
  python3 -c 'import re,json,sys; g=json.loads(re.search(r"id=\"guide\">(.*?)</script>", open(sys.argv[1]).read(), re.S).group(1)); s=g.pop("services",{}); print(json.dumps(g)); print("SERVICES", json.dumps(s))' index.html \
    | grep -inoE 'netecho|plex|jellyfin|emby|usenet|newshosting|nzbgeek|sonarr|radarr|lidarr|prowlarr|bazarr|qbittorrent|sabnzbd|immich|tautulli|overseerr|seerr|tailscale|truenas|debian|docker|ntfy|restic|homepage|\bI\b|\bmy\b|\bme\b' \
    | grep -iv '^2:\(plex\|jellyfin\|usenet\|newshosting\|nzbgeek\)$' || echo clean
  ```
  (Line 1 is the rest of the guide, line 2 the services block, where only the service names are
  allowed.)
  Product names that happen to match (none today) are the only acceptable hits.

## 9. Build, check, publish

1. Copy `template.html` to `<scratchpad>/<recipient>-buyers-guide/index.html`.
2. Replace the JSON block and set `<title><Recipient>'s Home Server Guide</title>`. Set
   `"sample": false`, `checked` to today's date, `fx` to the rate used, `sources` to the stores
   and the date.
3. Check: the banned-word check above prints `clean` (it fails loudly if the JSON doesn't parse),
   and the page renders – `google-chrome --headless=new --dump-dom file://…` shows every
   `data-total` filled; screenshot at 1200 and 390 px wide and look at both.
4. Publish with the Artifact tool (load `artifact-design` first, as it requires; the template
   already meets its page contract), `icon: "server"`. It's private; give the owner the link and a
   short summary: the four totals, the cheapest drive per TB delivered, the UPS pick, and year one
   of subscriptions with Plex and with Jellyfin.
5. To refresh a guide later: read the existing artifact, re-check every price with the same steps,
   and republish to the same URL.
