# Corpus sources

## NIST SP 800-53 Rev. 5 (public domain)

- Source: `NIST_SP-800-53_rev5_catalog_load.csv`, downloaded on 2026-12-08 from the official NIST CSRC downloads page
  <https://csrc.nist.gov/projects/risk-management/sp800-53-controls/downloads>
  (<https://csrc.nist.gov/CSRC/media/Projects/risk-management/800-53%20Downloads/800-53r5/NIST_SP-800-53_rev5_catalog_load.csv>).
- SHA-256 of the downloaded file: `1f2a1ef9ca92e8ad235ca052467e6bc15d7b96777250b7a81f4e530cad503690`.
- License: work of the U.S. Government, not subject to copyright in the United States (17 U.S.C. 105).
- `wiki/*.md`: 20 controls (control text, discussion, related controls) rendered as wiki pages; links point to the other
  pages of this wiki. `files/nist-sp800-53r5-ac-ia-controls.csv`: the 37 base controls of the AC and IA families.
  Text is unchanged apart from whitespace.

## Internal policies of Larkspur Analytics (fictitious)

Larkspur Analytics does not exist. Every person, email address (`*.example`, reserved by RFC 2606) and phone number
(`+1-555-01xx`, reserved for fiction) is invented. No real data is in this corpus.

| File | Format | How it was generated |
|---|---|---|
| `files/policies/incident-response-runbook.md` | Markdown with a table | written by hand |
| `files/policies/acceptable-use-policy.html` | HTML | written by hand |
| `files/policies/data-retention-schedule.csv` | CSV | written by hand |
| `files/policies/access-review-standard.pdf` | PDF with a table | HTML printed with `chrome --headless --print-to-pdf` |
| `files/policies/password-standard.png` | PNG (text in an image) | HTML captured with `chrome --headless --screenshot` |
| `files/policies/security-awareness-briefing.mp3` | MP3 speech | macOS `say`, encoded with `ffmpeg -ac 1 -ar 16000 -b:a 32k` |

Each file under `files/` has a `<name>.meta.json` sidecar with author, domain and version; wiki pages carry the same
fields in front matter.
