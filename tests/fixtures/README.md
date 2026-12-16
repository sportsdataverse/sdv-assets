# Test fixtures

| file | provenance |
|---|---|
| `cba_teamList.json` | The whole body of `GET https://data-server.cbaleague.com/api/teams/teamList` (sent with `Referer: https://www.cbaleague.com/data/`), captured from a residential IP on 2026-12-15. It is AES-128-ECB ciphertext, as the API serves it. |
| `tpbl_aquas.webp` | `GET https://assets.tpbl.basketball/frontend/_nuxt/aquas.CB-Rq9NB.webp` with `Referer: https://tpbl.basketball/` and this package's User-Agent, captured from a residential IP on 2026-12-15T22:43Z (HTTP 200, `binary/octet-stream`, 37,548 bytes, sha256 `38b951b3605cd012c00251a3432db0cc133229789e0205a253b470ce131683c9`). It is the Kaohsiung Aquas logo, TPBL team id 2. |
