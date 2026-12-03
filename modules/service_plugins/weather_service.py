*** CAP link fix and text-first alert formatting

**Problem 1 — alert links point at raw `.cap` XML files.**

The NWS ATOM feed (`api.weather.gov/alerts/active.atom?point=...`) publishes each alert's only link as `rel="alternate"` pointing to the CAP XML file:

```xml
<link rel="alternate" href="https://api.weather.gov/alerts/urn:oid:2.49.0....cap"/>
```

In `_parse_alert_entry`, the classification treats any `rel="alternate"` link as an HTML link and prefers it, so the `.cap` URL is selected before `_convert_cap_url_to_html()` (which already strips `.cap` and would produce the readable GeoJSON URL) ever runs. Result: users receive a shortened link (v.gd/is.gd) that resolves to a `.cap` XML file download.

Example alert as received on-mesh:

```
🟠Winter Storm Warning ... til 5AM by NWS POCA https://v.gd/xxxxx
```

Fix: classify CAP/XML links by file signature (`cap+xml` type, `.cap`/`.xml` suffix) regardless of the `rel` attribute, so `_convert_cap_url_to_html()` handles them and the alert links to the readable GeoJSON view (`https://api.weather.gov/alerts/<id>`).

**Problem 2 — a link is less useful on mesh than the alert's own text.**

Even a readable link costs most of the remaining budget and requires a browser. The alert payload already contains the useful text: the `* WHAT...` sentence from the summary (e.g. "Heavy snow expected. Total snow accumulations up to 3 to 6 inches...") or the `NWSheadline`. This PR changes `_format_alert_compact` to prefer a trimmed text snippet over the link, falling back to the shortened link only when there is no usable text and room to spare, and keeping the `🔗` hint when nothing fits.

Details:

- Snippet source: the `* WHAT...` sentence first (the `NWSheadline` is usually redundant with the base line, e.g. "WINTER STORM WARNING IN EFFECT FROM 8 AM FRIDAY TO..."); falls back to the headline with the "IN EFFECT..." tail stripped.
- Budget lowered from 130 to 125 chars: `len()` counts the severity emoji as 1 char but it occupies 4 UTF-8 bytes, so this keeps real headroom under the ~130-char mesh limit.
- Word-boundary truncation with `…` marker.

Resulting alert format:

```
🟠Winter Storm Warning ... til 5AM by NWS POCA - Heavy snow expected. Total snow accumulations up to 3 t…
```

Both fixes verified against the live NWS ATOM feed with current active alerts.