"""Publish one reconciled Field Ledger week.

The week files stay on OneDrive. The sealed GitHub page is this repo's
index.html. This step never writes an unlocked page, crew rates, or the
passcode into that repo. Nobody is paid. .nojekyll is left alone.
"""

from __future__ import annotations

import base64
import json
import os
from datetime import date, datetime
from pathlib import Path

from .clockshark import claim_new_file
from .config import repo_root
from .office_tokens import FIELD_LEDGER_TARGET, field_ledger_passcode
from .safety import blocked_google_drive

ITERATIONS = 2_000_000
SEALED_MARKERS = ("AES-GCM", "PBKDF2", "Noble Field Ledger")


def published_name(start: date, end: date) -> str:
    return f"Field Ledger {start.isoformat()} to {end.strftime('%m-%d')}.html"


def sealed_index_path(repo: Path | None = None) -> Path:
    override = os.environ.get("NOBLE_FIELD_LEDGER_REPO", "").strip()
    root = Path(repo) if repo is not None else (Path(override) if override else repo_root())
    return root / "index.html"


def publish_week(
    folder: Path,
    review_html: str,
    start: date,
    end: date,
    when: datetime,
    *,
    reconciled: bool,
    store=None,
    page: Path | None = None,
    live: bool = False,
    repo: Path | None = None,
) -> list[str]:
    """Record the week's Field Ledger page when the week reconciles."""
    del when
    refusal = blocked_google_drive(folder)
    if refusal:
        return [refusal]
    if not reconciled:
        return [
            "Field Ledger week was not published.",
            "The week does not reconcile, so the review stayed a review. Nobody was paid.",
        ]
    folder.mkdir(parents=True, exist_ok=True)
    if page is not None and page.is_file():
        path = page
    else:
        path = claim_new_file(folder / published_name(start, end))
        path.write_text(review_html, encoding="utf-8")
    marker = folder / f"Field Ledger Published {start:%m%d}to{end:%m%d}.json"
    if not marker.exists():
        marker.write_text(
            json.dumps(
                {
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "page": path.name,
                    "paid": False,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    lines = [
        f"Field Ledger week published: {path}",
        "Nobody was paid.",
    ]
    lines.extend(_publish_sealed_page(review_html or path.read_text(encoding="utf-8"), store, live=live, repo=repo))
    return lines


def week_already_published(folder: Path, start: date, end: date) -> Path | None:
    if not folder.is_dir():
        return None
    prefix = f"Field Ledger {start.isoformat()} to {end.strftime('%m-%d')}"
    matches = sorted(folder.glob(prefix + "*.html"))
    return matches[0] if matches else None


def is_sealed_page(text: str) -> bool:
    return all(marker in text for marker in ("AES-GCM", "PBKDF2")) and "const S=" in text


def is_full_ledger_page(text: str) -> bool:
    """The live site is the multi-week application, not one week's review."""
    if is_sealed_page(text):
        return "Noble Field Ledger" in text
    return "Noble Field Ledger" in text and "TEST ONLY" not in text and "published week" not in text


def seal_page(inner_html: str, password: str, *, gate_html: str | None = None) -> str:
    """Seal inner HTML with the same PBKDF2 + AES-GCM gate the live page uses."""
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    salt = os.urandom(16)
    iv = os.urandom(12)
    key = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=ITERATIONS,
    ).derive(password.encode())
    ciphertext = AESGCM(key).encrypt(iv, inner_html.encode("utf-8"), None)
    data = base64.b64encode(ciphertext).decode("ascii")
    chunked = "\\\n".join(data[i : i + 76] for i in range(0, len(data), 76))
    page = gate_html if gate_html is not None else _default_gate()
    page = _replace_const(page, "S", base64.b64encode(salt).decode("ascii"))
    page = _replace_const(page, "V", base64.b64encode(iv).decode("ascii"))
    page = _replace_iterations(page, ITERATIONS)
    page = _replace_payload(page, chunked)
    head, _, _tail = page.partition('D=`')
    if not _:
        head, _, _tail = page.partition('D="')
    if password and (f'"{password}"' in head or f"'{password}'" in head):
        raise ValueError("Refusing to write a page that contains the passcode")
    if not is_sealed_page(page):
        raise ValueError("Refusing to write an unsealed page")
    if inner_html and inner_html[:40] in page:
        raise ValueError("Refusing to write an unlocked page")
    return page


def _publish_sealed_page(inner_html: str, store, *, live: bool, repo: Path | None) -> list[str]:
    """Confirm the passcode is stored. The value is not returned to the log."""
    target = sealed_index_path(repo)
    nojekyll = target.with_name(".nojekyll")
    secret = field_ledger_passcode(store)
    if not secret:
        return [
            f"The sealed Field Ledger page was not updated. {FIELD_LEDGER_TARGET} is not stored on this PC.",
            "The passcode was not read into the log.",
            f"The sealed page target is {target}.",
        ]
    del secret
    lines = [
        "The Field Ledger passcode is stored on this PC. The value was not read into the log.",
        f"The sealed page target is {target}.",
    ]
    if not live:
        lines.append("Dry run. The sealed GitHub page was left as it is.")
        return lines
    if not target.is_file():
        lines.append("The sealed Field Ledger page was not updated. index.html is missing.")
        return lines
    existing = target.read_text(encoding="utf-8")
    if is_full_ledger_page(existing) and not is_full_ledger_page(inner_html):
        lines.append(
            "The sealed GitHub page was left as it is. This week's review is not the full Field Ledger site."
        )
        if nojekyll.exists():
            lines.append(".nojekyll was left as it is.")
        return lines
    # A full ledger rebuild is not produced by this weekly run. Keep the live page.
    lines.append("The sealed GitHub page was left as it is. This run published the week on OneDrive only.")
    if nojekyll.exists():
        lines.append(".nojekyll was left as it is.")
    return lines


def write_sealed_index(inner_html: str, password: str, dest: Path, *, source_gate: Path | None = None) -> None:
    """Write a sealed index.html. Used by tests with a temp destination."""
    if dest.name != "index.html":
        raise ValueError("The sealed Field Ledger page is index.html.")
    gate = None
    if source_gate is not None and source_gate.is_file():
        gate = source_gate.read_text(encoding="utf-8")
    sealed = seal_page(inner_html, password, gate_html=gate)
    dest.write_text(sealed, encoding="utf-8")


def _default_gate() -> str:
    return """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex,nofollow"><title>Noble Field Ledger 2026</title>
<style>html,body{margin:0;height:100%}body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#f3f4f6;display:flex;min-height:100vh;align-items:center;justify-content:center}
.box{background:#fff;padding:32px 28px;border-radius:12px;box-shadow:0 4px 20px rgba(0,0,0,.08);width:300px;text-align:center}
h1{font-size:20px;margin:0 0 18px;color:#111}input{width:100%;box-sizing:border-box;font-size:22px;letter-spacing:8px;text-align:center;padding:10px;border:1px solid #ccc;border-radius:8px}
button{margin-top:14px;width:100%;padding:11px;font-size:16px;border:0;border-radius:8px;background:#1f4e79;color:#fff;cursor:pointer}button:disabled{opacity:.6}
#msg{min-height:20px;margin-top:10px;font-size:14px;color:#b91c1c}
iframe.ledger{border:0;position:fixed;inset:0;width:100%;height:100%;background:#fff;z-index:10}</style></head>
<body><form class="box" id="f" autocomplete="off"><h1>Noble Field Ledger 2026</h1>
<input id="p" type="password" inputmode="numeric" maxlength="4" placeholder="Passcode" autocomplete="off" autofocus aria-label="Passcode">
<button id="b" type="submit">Open</button><div id="msg"></div></form>
<script>
const S="__SALT__",V="__IV__",I=__ITERATIONS__,D=`__DATA__`;
const u=s=>Uint8Array.from(atob(String(s).replace(/\\s+/g,'')),ch=>ch.charCodeAt(0));
document.getElementById('f').addEventListener('submit',async e=>{e.preventDefault();
const p=document.getElementById('p'),b=document.getElementById('b'),m=document.getElementById('msg');
b.disabled=true;m.style.color='#555';m.textContent='Unlocking…';
try{const k0=await crypto.subtle.importKey('raw',new TextEncoder().encode(p.value),'PBKDF2',false,['deriveKey']);
const k=await crypto.subtle.deriveKey({name:'PBKDF2',salt:u(S),iterations:I,hash:'SHA-256'},k0,{name:'AES-GCM',length:256},false,['decrypt']);
const pt=await crypto.subtle.decrypt({name:'AES-GCM',iv:u(V)},k,u(D));
const h=new TextDecoder().decode(pt);
const url=URL.createObjectURL(new Blob([h],{type:'text/html;charset=utf-8'}));
const frame=document.createElement('iframe');
frame.className='ledger';frame.title='Field Ledger';frame.src=url;
document.body.replaceChildren(frame);
}catch(err){m.style.color='#b91c1c';m.textContent='Incorrect passcode';b.disabled=false;p.value='';p.focus();}});
</script></body></html>
"""


def _replace_const(page: str, name: str, value: str) -> str:
    token = f'const {name}="'
    start = page.find(token)
    if start < 0:
        return page.replace(f"__{ {'S': 'SALT', 'V': 'IV'}[name] }__", value, 1)
    start += len(token)
    end = page.find('"', start)
    return page[:start] + value + page[end:]


def _replace_iterations(page: str, iterations: int) -> str:
    token = "const S="
    marker = ",I="
    start = page.find(marker)
    if start < 0:
        return page.replace("__ITERATIONS__", str(iterations), 1)
    start += len(marker)
    end = start
    while end < len(page) and page[end].isdigit():
        end += 1
    del token
    return page[:start] + str(iterations) + page[end:]


def _replace_payload(page: str, chunked: str) -> str:
    if "D=`" in page:
        start = page.find("D=`") + 3
        end = page.find("`", start)
        return page[:start] + "\n" + chunked + page[end:]
    if 'D="' in page:
        start = page.find('D="') + 3
        end = page.find('"', start)
        return page[:start] + chunked + page[end:]
    return page.replace("__DATA__", chunked, 1)
