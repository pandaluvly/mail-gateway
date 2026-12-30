# mail-gateway

A small internal API that lets agents and scripts read several Gmail / Google Workspace mailboxes, save drafts with attachments, and send a draft you approved. **It only sends a message that already sits in Drafts**, by id, never text passed in the request. It can mark, archive and label mail. It cannot delete it.

- Python standard library only, no database, no stored mail.
- One API key per client, limited to chosen mailboxes and to read (`doc`), draft (`nhap`) send (`gui`) and tidy (`don`) rights.
- A draft is sent at most once, even after a restart, and at most `MAX_SENDS_PER_DAY` (20) messages go out per day (counted since the last restart). The sent draft moves to Trash.
- Optional `SENDER_<NAME>` and `SIGNATURE_<NAME>` set the display name and signature of a mailbox.
- Automated mail is flagged `tu_dong` from its headers and sender address.
- Reading never marks a message as read (`EXAMINE` + `BODY.PEEK`).
- One-time codes, passwords and keys are masked in messages that look like security mail, and links are cut to their domain. This is pattern matching on English and Vietnamese text, so it can miss some.

Command names, parameters and messages are in Vietnamese.

## Run

```bash
python3 -m mailgw.newkey doc,nhap '*'   # stdout: the key; stderr: the value for API_KEY_<NAME>
export MAILBOX_WORK='me@example.com:<app password>' API_KEY_LAPTOP='<value from stderr>'
python3 -m mailgw.server                # listens on 127.0.0.1:8791
```

Create the app password at <https://myaccount.google.com/apppasswords> (needs 2-step verification). A `Dockerfile` is included. Keep the port on localhost or a private network: the API speaks plain HTTP.

## API

`POST /v1/<command>`, header `Authorization: Bearer mg_…`, JSON body. `GET /healthz` needs no key.

| Command | Body | Does |
|---|---|---|
| `hop` | `kiem` | list mailboxes; `kiem: true` also tries to sign in to each |
| `moi` | `hop`, `gio` (24), `chua_doc`, `tat_ca`, `limit` (20) | new inbox mail from the last `gio` hours; promotions and social are skipped unless `tat_ca` |
| `tim` | `q`, `hop`, `limit` (10) | Gmail search syntax |
| `doc` | `hop`, `id`, `tu_ky_tu` | read one message; attachments by name only. Text comes in parts of 12,000 characters: when `doc_tiep` is present, send it back as `tu_ky_tu` to get the next part |
| `nhap-tra-loi` | `hop`, `id`, `noi_dung`, `cc_het`, `file_kem` | save a reply draft in the same thread |
| `nhap-moi` | `hop`, `toi`, `tieu_de`, `noi_dung`, `cc`, `file_kem` | save a new draft; returns its `id` |
| `nhap-sua` | `hop`, `id`, `noi_dung`, `tieu_de`, `bo_file_cu`, `file_kem` | replace the text of a plain-text draft; recipients, files and the quoted mail stay. The old draft moves to Trash and the `id` changes |
| `gui` | `hop`, `id` | send that draft |
| `file` | `hop`, `id`, `so` | download attachment number `so` as base64, up to 15 MB. A nested message comes back as `.eml`, unless it holds a code or password |
| `cho` | `chieu`, `ngay` (3), `hop` | `toi`: mail from people you have not answered; `ho`: mail you sent more than `ngay` days ago that got no answer |
| `don` | `hop`, `ids` (comma separated, up to 50), `viec`, `nhan` | `da-doc`, `chua-doc`, `luu-tru`, `hop-den`, `them-nhan`, `bo-nhan` |

`file_kem` is `[{"ten": "quote.pdf", "du_lieu": "<base64>"}]`, up to 10 files and 15 MB in total. If `gui` returns `chua_ro: true`, the message may have gone out: check Sent, do not retry.

Leave out `hop` to cover every mailbox the key can see. If one mailbox fails, the others are still returned and `loi` names the failure.
Errors return `{"error": "…"}`: 400 bad input, 401 key, 403 rights, 502 Gmail, 503 busy.

## Command line

```bash
ln -s "$PWD/tools/mgw" ~/.local/bin/mgw
export MG_URL=http://localhost:8791     # key: MG_API_KEY, or macOS keychain mail-gateway-api / mgw-cli
mgw moi --gio 48
mgw tim "from:lan has:attachment newer_than:30d"
mgw xem work 1852000000000000000        # read every attachment of that message
```

### Reading attachments

`mgw xem <hop> <id> [<so>]` downloads attachments to a private temp folder and prints the path of the original, of the extracted text and of any images. It runs on the client, never on the server that holds the mailbox passwords.

- Text: pdf, docx, pptx, doc, rtf, odt, ppt, odp, csv, txt, xml, html, eml. Spreadsheets become one `.csv` per sheet. Images are scaled down. PDF pages with little or no text are rendered as images (first 10). Files inside a zip or eml are read too.
- Password-protected PDFs (bank statements): run `mgw mk them <sender address>` once in a terminal. The password goes into the macOS keychain, and later PDFs from that sender open by themselves. `mgw mk xoa <sender address>` removes it.
- Other encrypted files, and damaged, empty or unsupported files are reported with the reason, and so is anything cut short.
- Each file is opened in a child process with a time limit, a disk limit and no API key in its environment. On macOS it also runs under `sandbox-exec`: no network, no home folder, no keychain. Other systems do not get that layer.
- Temp files are deleted after 60 minutes. `mgw xem --xoa` deletes them now.
- docx, xlsx, pptx, zip, eml and text need only Python. PDF needs poppler (`brew install poppler`). Old Office formats and OpenDocument need LibreOffice or, on macOS, the built-in `textutil`; scaling images needs `sips` (macOS).

## Tests

`python3 -m unittest discover` (fake IMAP server, made-up files, no network). Tests for a file type are skipped when the tool that reads it is missing; CI has poppler but not LibreOffice, `textutil` or `sips`.

`main` only accepts commits whose `verify` check is green, so changes go through a pull request. Coolify deploys `main` when `mailgw/**` or `Dockerfile` changes.
