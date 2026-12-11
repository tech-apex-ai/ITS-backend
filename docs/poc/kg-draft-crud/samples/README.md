# KG draft sample requests (V2GraphSave)

Every file here is a request body in the frontend's **V2GraphSave** contract
([`docs/contracts/V2GraphSave.schema.json`](../../../contracts/V2GraphSave.schema.json)).
They are generated from `services/api/app/interface/examples.py`, so they are the same
payloads that the Swagger examples and the automated tests use.

The V1 samples (`slo_id` / `x` / `y` nodes, `from` / `to` edges) were removed: the API no
longer accepts that format.

## Run them in order

`expected_edit_revision` in each file assumes that the earlier files were sent to **the
same draft**, in this order.

| # | File | Send as | Expected result |
|---|---|---|---|
| 1 | `01-create.json` | `POST /kg/drafts?curriculum_id=curriculum-math-06` | **201**: `edit_revision` 1, `version_number` 1, 6 nodes, 7 edges, `Location` header |
| 2 | `02-semantic-update.json` | `PUT /kg/drafts/{id}` | **200**: `edit_revision` 2, `version_number` 2, `based_on_version_id` = v1, `changes.version_created` true |
| 3 | `03-layout-only.json` | `PUT /kg/drafts/{id}` | **200**: `edit_revision` 3, `version_number` **still 2**, `content_changed` false, `layout_changed` true. `title` is omitted, so the stored title is kept |
| 4 | `04-stale-revision.json` | `PUT /kg/drafts/{id}` | **409** `EDIT_REVISION_CONFLICT`, `details.expected_edit_revision` 1, `details.current_edit_revision` 3. Nothing changes |
| 5 | `05-invalid-edge.json` | `PUT /kg/drafts/{id}` | **422** `EDGE_TARGET_NOT_FOUND`. Revision stays 3 |
| 6 | `06-prerequisite-cycle.json` | `PUT /kg/drafts/{id}` | **422** `PREREQUISITE_CYCLE`. The message lists the cycle path |
| 7 | `07-layout-unknown-node.json` | `PUT /kg/drafts/{id}` | **422** `LAYOUT_UNKNOWN_NODE`: a position is keyed by a UUID that is not a node |
| 8 | `08-extra-field.json` | `POST /kg/drafts?curriculum_id=curriculum-math-06` | **422** `REQUEST_VALIDATION_FAILED`, `loc` `["body","curriculum_id"]`. The contract forbids extra fields |

After these: `GET /kg/drafts/{id}/versions` lists v2 (current) and v1;
`GET /kg/versions/{v1 id}` still returns the original 6-node graph;
`DELETE /kg/drafts/{id}?expected_edit_revision=3` returns **204**.

## Swagger

Start the backend (see [../README.md](../README.md)), then open <http://127.0.0.1:8000/docs>.

1. Click **Authorize** and enter `dev-token-teacher-001`.
2. `POST /kg/drafts` and `PUT /kg/drafts/{draft_id}` have an **Examples** drop-down with
   the same scenarios. Or paste a file from this folder.
3. Set `curriculum_id` to `curriculum-math-06` on POST.

## PowerShell (Windows PowerShell 5.1)

`Invoke-RestMethod` throws on 4xx responses, so `curl.exe` is used: it prints the
error body. Run from the repository root.

```powershell
$H = @('-H', 'Authorization: Bearer dev-token-teacher-001', '-H', 'Content-Type: application/json')
$S = 'docs/poc/kg-draft-crud/samples'
$B = 'http://127.0.0.1:8000'

# 1. create
$draft = curl.exe -s @H -X POST "$B/kg/drafts?curriculum_id=curriculum-math-06" --data-binary "@$S/01-create.json" | ConvertFrom-Json
$id = $draft.id; $v1 = $draft.version_id
"draft $id  revision $($draft.edit_revision)  v$($draft.version_number)"

# 2 to 7: each prints the HTTP status, then the body
foreach ($f in '02-semantic-update', '03-layout-only', '04-stale-revision', '05-invalid-edge', '06-prerequisite-cycle', '07-layout-unknown-node') {
    "--- $f"
    curl.exe -s -w "`nHTTP %{http_code}`n" @H -X PUT "$B/kg/drafts/$id" --data-binary "@$S/$f.json"
}

# 8. extra field
curl.exe -s -w "`nHTTP %{http_code}`n" @H -X POST "$B/kg/drafts?curriculum_id=curriculum-math-06" --data-binary "@$S/08-extra-field.json"

# history, old snapshot, delete
curl.exe -s @H "$B/kg/drafts/$id/versions"
curl.exe -s @H "$B/kg/versions/$v1"
curl.exe -s -w "HTTP %{http_code}`n" @H -X DELETE "$B/kg/drafts/${id}?expected_edit_revision=3"
```

## Request Journey for one request

Send a request with your own `X-Request-ID` (8 to 64 characters: letters, digits, `.`, `_`, `-`), then read its
trace. Traces are in memory, available from localhost only, and hold summaries:
no graph content, no `source_refs`, no tokens.

```powershell
curl.exe -s @H -H 'X-Request-ID: my-layout-save-01' -X PUT "$B/kg/drafts/$id" --data-binary "@$S/03-layout-only.json"
curl.exe -s "$B/dev/traces/my-layout-save-01"
```
