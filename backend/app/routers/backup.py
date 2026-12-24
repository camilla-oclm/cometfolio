from fastapi import APIRouter, HTTPException, Request

from app.services import backup_download

router = APIRouter(prefix="/api/backup", tags=["backup"])


@router.get("/download")
def download_backup(request: Request):
    """A fresh snapshot of the whole database, integrity-checked and gzipped,
    as an attachment (portfolio-backup-<stamp>.db.gz) — the Settings page's
    Download backup button. Restore it with deploy/restore-on-pi.sh.

    Same-origin only: the file holds everything, the stored API key and
    webhook included. The app has no login and the cross-site guard covers
    writes only, so this read answers only when the browser says the request
    came from the app's own page (Sec-Fetch-Site: same-origin). A foreign
    page, a typed or pasted address ("none"), curl and the server-side
    article fetcher (no such header) are refused with 403. One download at
    a time: 409 while another is prepared or sent. A plain ``def`` route, so
    the snapshot and the gzip run in a worker thread, off the event loop."""
    if request.headers.get("sec-fetch-site", "").strip().lower() != "same-origin":
        raise HTTPException(
            403,
            "Backup download refused: start it with the Download backup button on the "
            "app's Settings page.",
        )
    try:
        return backup_download.prepare()
    except backup_download.Busy:
        raise HTTPException(
            409, "A backup download is already being prepared or sent: try again when it ends."
        )
    except FileNotFoundError:
        raise HTTPException(404, "There is no database to back up yet.")
