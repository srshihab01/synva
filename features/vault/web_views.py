import html
import re
import time
from urllib.parse import quote

from aiohttp import web

from core import config
from features.vault.manager import (
    get_lock,
    get_vault,
    purge_vault_completely,
    save_vault,
)
from security.crypto import (
    make_cookie_token,
    make_stream_token,
    verify_cookie_token,
    verify_stream_token,
    verify_vault_password,
)
from security.throttle import vault_throttle

_PREVIEW_BOT_RE = re.compile(
    r"(telegrambot|twitterbot|facebookexternalhit|whatsapp|discordbot|slackbot|skypeuripreview)",
    re.IGNORECASE,
)


def _is_preview_bot(request: web.Request) -> bool:
    ua = request.headers.get("User-Agent", "")
    return bool(_PREVIEW_BOT_RE.search(ua))


def _security_headers(resp: web.Response) -> web.Response:
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    resp.headers["Pragma"] = "no-cache"
    resp.headers["Expires"] = "0"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def _render_status_page(title: str, subtitle: str, status: int = 404, bot_link: str = "") -> web.Response:
    btn_html = (
        f'<a href="{html.escape(bot_link, quote=True)}" class="btn">🤖 Open in Telegram</a>'
        if bot_link
        else ""
    )
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <title>{html.escape(title)} - {config.BOT_NAME}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background: #07090e; color: #f1f5f9; display: flex; align-items: center; justify-content: center; min-height: 100vh; padding: 20px; }}
        .card {{ width: 100%; max-width: 440px; background: rgba(18, 24, 38, 0.95); border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 20px; padding: 32px 24px; text-align: center; box-shadow: 0 20px 40px rgba(0,0,0,0.7); }}
        h3 {{ font-size: 20px; font-weight: 700; margin-bottom: 12px; color: #f8fafc; }}
        p {{ color: #94a3b8; font-size: 14px; line-height: 1.6; margin-bottom: 20px; }}
        .btn {{ display: inline-block; background: linear-gradient(135deg, #0284c7, #2563eb); color: #fff; padding: 12px 24px; font-size: 14px; font-weight: 600; text-decoration: none; border-radius: 12px; transition: opacity 0.2s; }}
        .btn:hover {{ opacity: 0.9; }}
    </style>
</head>
<body>
    <div class="card">
        <h3>{html.escape(title)}</h3>
        <p>{html.escape(subtitle)}</p>
        {btn_html}
    </div>
</body>
</html>"""
    resp = web.Response(text=page, status=status, content_type="text/html")
    return _security_headers(resp)


def _render_password_page(filename: str, error_msg: str = "") -> web.Response:
    safe_file = html.escape(filename, quote=True)
    err_html = f'<div class="err">{html.escape(error_msg)}</div>' if error_msg else ""
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <title>Locked Media - {config.BOT_NAME}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background: #07090e; color: #f1f5f9; display: flex; align-items: center; justify-content: center; min-height: 100vh; padding: 20px; }}
        .card {{ width: 100%; max-width: 420px; background: rgba(18, 24, 38, 0.95); border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 22px; padding: 32px 24px; text-align: center; box-shadow: 0 20px 50px rgba(0,0,0,0.8); }}
        .icon {{ font-size: 40px; margin-bottom: 14px; }}
        h3 {{ font-size: 19px; font-weight: 700; color: #f8fafc; margin-bottom: 8px; }}
        p {{ color: #94a3b8; font-size: 13.5px; line-height: 1.5; margin-bottom: 18px; }}
        .err {{ background: rgba(239, 68, 68, 0.15); border: 1px solid rgba(239, 68, 68, 0.3); color: #f87171; padding: 10px; border-radius: 10px; font-size: 13px; font-weight: 500; margin-bottom: 14px; }}
        input {{ width: 100%; padding: 14px 16px; border-radius: 12px; border: 1px solid rgba(255,255,255,0.12); background: #0c1017; color: #fff; font-size: 15px; outline: none; margin-bottom: 14px; transition: border-color 0.2s; text-align: center; }}
        input:focus {{ border-color: #38bdf8; }}
        button {{ width: 100%; background: linear-gradient(135deg, #10b981, #059669); color: #fff; border: none; padding: 14px; font-size: 15px; font-weight: 700; border-radius: 12px; cursor: pointer; transition: opacity 0.2s; }}
        button:hover {{ opacity: 0.9; }}
    </style>
</head>
<body>
    <div class="card">
        <div class="icon">🔒</div>
        <h3>Protected Media</h3>
        <p>Enter the password set by the creator to unlock.</p>
        {err_html}
        <form method="POST" action="/sr/{safe_file}">
            <input type="password" name="password" placeholder="Enter password..." required autofocus autocomplete="off" />
            <button type="submit">Unlock Media</button>
        </form>
    </div>
</body>
</html>"""
    resp = web.Response(text=page, status=200, content_type="text/html")
    return _security_headers(resp)


def _render_media_response(
    filename: str,
    media_data: dict,
    rule: dict,
    set_unlock: bool = False,
    set_seen: bool = False,
) -> web.Response:
    vid = rule["vault_id"]
    is_protected = bool(rule.get("password_hash"))
    ttl = 120 if is_protected else 900
    vt = quote(make_stream_token(filename, vid, ttl=ttl), safe="")
    file_type = media_data.get("fileType", "file")
    safe_file = html.escape(filename, quote=True)
    stream_url = f"/dl/{safe_file}?vt={vt}"
    file_size = html.escape(media_data.get("size", "N/A"))

    if is_protected:
        download_btn_html = ""
    else:
        download_url = f"/dl/{safe_file}?download=1&vt={vt}"
        download_btn_html = f'<a href="{download_url}" class="btn-dl" download>📥 Download File</a>'

    media_class = "protected-media" if is_protected else ""
    if file_type in ("photo", "sticker", "gif"):
        media_element = f'<img src="{stream_url}" class="{media_class}" alt="Media Viewer" draggable="false" />'
    elif file_type == "video":
        controls_opts = 'controls controlsList="nodownload noplaybackrate" disablePictureInPicture' if is_protected else 'controls'
        media_element = f'<video src="{stream_url}" class="{media_class}" {controls_opts} autoplay playsinline></video>'
    elif file_type in ("audio", "voice"):
        controls_opts = 'controls controlsList="nodownload"' if is_protected else 'controls'
        media_element = f'<audio src="{stream_url}" class="{media_class}" {controls_opts} autoplay></audio>'
    else:
        media_element = '<p style="color:#94a3b8; padding: 20px;">Protected Document Ready</p>'

    shield_html = """
    <div id="blackout-shield"></div>
    <div id="blackout-banner">⚠️ Protected Content • Screen Capture Restricted</div>
    <script>
    (function() {
        const shield = document.getElementById('blackout-shield');
        const banner = document.getElementById('blackout-banner');
        const target = document.querySelector('.media-box');
        let locked = false;

        function blackout() {
            if (shield) shield.style.display = 'block';
            if (banner) banner.style.display = 'flex';
            if (target) target.style.visibility = 'hidden';
            locked = true;
        }

        function restore() {
            if (!locked) return;
            setTimeout(function() {
                if (shield) shield.style.display = 'none';
                if (banner) banner.style.display = 'none';
                if (target) target.style.visibility = 'visible';
                locked = false;
            }, 300);
        }

        window.addEventListener('blur', blackout);
        window.addEventListener('focus', restore);
        document.addEventListener('visibilitychange', function() {
            if (document.hidden) blackout();
            else restore();
        });

        window.addEventListener('keydown', function(e) {
            if (e.key === 'PrintScreen' || e.keyCode === 44 ||
                (e.ctrlKey && (e.key === 'p' || e.key === 's' || e.key === 'u')) ||
                (e.metaKey && e.shiftKey)) {
                blackout();
                setTimeout(restore, 1600);
            }
        });
        window.addEventListener('keyup', function(e) {
            if (e.key === 'PrintScreen' || e.keyCode === 44) {
                blackout();
                setTimeout(restore, 1600);
            }
        });

        document.addEventListener('contextmenu', function(e) { e.preventDefault(); });
        document.addEventListener('dragstart', function(e) { e.preventDefault(); });
    })();
    </script>
    """ if is_protected else ""

    protection_css = """
        #blackout-shield { position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; background: #000 !important; z-index: 999998; display: none; }
        #blackout-banner { position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; z-index: 999999; display: none; align-items: center; justify-content: center; color: #ef4444; font-size: 16px; font-weight: 700; background: rgba(0,0,0,0.98); pointer-events: none; }
        .protected-media { -webkit-user-select: none; -moz-user-select: none; -ms-user-select: none; user-select: none; -webkit-touch-callout: none; pointer-events: auto; }
    """ if is_protected else ""

    viewer_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="utf-8">
    <title>View Media - {config.BOT_NAME}</title>
    <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background: #07090e; color: #f1f5f9; display: flex; align-items: center; justify-content: center; min-height: 100vh; padding: 16px; }}
        .card {{ width: 100%; max-width: 580px; background: rgba(18, 24, 38, 0.95); border: 1px solid rgba(255, 255, 255, 0.08); border-radius: 22px; padding: 24px; text-align: center; box-shadow: 0 20px 50px rgba(0,0,0,0.85); }}
        .badge {{ display: inline-block; background: rgba(56, 189, 248, 0.15); color: #38bdf8; border: 1px solid rgba(56, 189, 248, 0.3); padding: 5px 14px; border-radius: 999px; font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.8px; margin-bottom: 12px; }}
        .media-box {{ margin: 12px 0 16px 0; display: flex; justify-content: center; align-items: center; background: #03060a; border-radius: 16px; padding: 8px; min-height: 220px; border: 1px solid rgba(255,255,255,0.04); overflow: hidden; }}
        .media-box img {{ max-width: 100%; max-height: 65vh; border-radius: 10px; object-fit: contain; }}
        .media-box video {{ width: 100%; max-height: 65vh; border-radius: 10px; outline: none; }}
        .media-box audio {{ width: 100%; margin: 24px 8px; }}
        .btn-dl {{ display: inline-block; background: linear-gradient(135deg, #0284c7, #2563eb); color: #fff; padding: 12px 28px; font-size: 14.5px; font-weight: 700; text-decoration: none; border-radius: 12px; margin-top: 6px; box-shadow: 0 4px 15px rgba(2, 132, 199, 0.35); }}
        .footer {{ margin-top: 16px; font-size: 11.5px; color: #64748b; font-weight: 500; }}
        {protection_css}
    </style>
</head>
<body>
    <div class="card">
        <div class="badge">{html.escape(file_type)} • {file_size}</div>
        <div class="media-box">
            {media_element}
        </div>
        {download_btn_html}
        <div class="footer">Protected by {config.BOT_NAME} Vault</div>
    </div>
    {shield_html}
</body>
</html>"""
    resp = web.Response(text=viewer_html, status=200, content_type="text/html")
    if set_unlock:
        resp.set_cookie(f"nm_unlock_{vid}", make_cookie_token("unlock", vid, ttl), httponly=True, samesite="Lax", max_age=ttl)
    if set_seen:
        resp.set_cookie(f"nm_seen_{vid}", make_cookie_token("seen", vid, 86400), httponly=True, samesite="Lax", max_age=86400)
    return _security_headers(resp)


async def render_web_viewer(request: web.Request, filename: str, media_data: dict) -> web.Response:
    if not media_data or not media_data.get("fileId"):
        return _render_status_page("❌ Media Expired or Purged", f"This media has passed its limit or was erased from the database.", 404)

    vid = media_data.get("vaultId") or filename
    rule = await get_vault(vid, media_data)
    if not rule or rule.get("revoked"):
        return _render_status_page("🗑️ Media Destroyed", "This media was permanently erased by the owner.", 410)

    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        await purge_vault_completely(vid, rule)
        return _render_status_page("⌛ Media Expired", "This media has passed its expiry time and was purged.", 410)

    if rule["access_mode"] in ("only_me", "specific"):
        bot_u = config.bot_state.get("username") or ""
        s_key = rule.get("share_key") or vid
        bot_link = f"https://t.me/{bot_u}?start={s_key}" if bot_u and s_key else ""
        return _render_status_page("🔒 Private Telegram Media", "This media is restricted to specific Telegram users.", 403, bot_link=bot_link)

    if _is_preview_bot(request):
        file_type = media_data.get("fileType", "file")
        return _render_status_page("🔐 Protected Content", f"Previewing {file_type.title()} via {config.BOT_NAME}", 200)

    if rule["password_hash"]:
        unlock_cookie = request.cookies.get(f"nm_unlock_{vid}", "")
        if not verify_cookie_token(unlock_cookie, "unlock", vid):
            if rule["max_views"] > 0 and rule["view_count"] >= rule["max_views"]:
                await purge_vault_completely(vid, rule)
                return _render_status_page("🚫 View Limit Reached", f"This media reached its maximum views and was deleted.", 410)
            return _render_password_page(filename)

    lock = get_lock(vid)
    set_seen = False
    async with lock:
        fresh = await get_vault(vid, media_data)
        if not fresh or fresh.get("revoked"):
            return _render_status_page("🗑️ Media Destroyed", "This media was purged.", 410)
        if fresh["max_views"] > 0:
            seen_cookie = request.cookies.get(f"nm_seen_{vid}", "")
            already_seen = fresh["max_views"] > 1 and verify_cookie_token(seen_cookie, "seen", vid)
            if not already_seen:
                if fresh["view_count"] >= fresh["max_views"]:
                    await purge_vault_completely(vid, fresh)
                    return _render_status_page("🚫 View Limit Reached", f"This media reached its view limit and was purged.", 410)
                fresh["view_count"] += 1
                await save_vault(fresh)
                set_seen = fresh["max_views"] > 1
        else:
            fresh["view_count"] += 1
            await save_vault(fresh)

    return _render_media_response(filename, media_data, fresh, set_seen=set_seen)


async def handle_web_unlock(request: web.Request, filename: str, media_data: dict) -> web.Response:
    if not media_data or not media_data.get("fileId"):
        return _render_status_page("❌ Media Expired or Purged", "This media link is invalid or expired.", 404)

    vid = media_data.get("vaultId") or filename
    rule = await get_vault(vid, media_data)
    if not rule or rule.get("revoked"):
        return _render_status_page("🗑️ Media Destroyed", "This media link has been purged.", 410)

    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        await purge_vault_completely(vid, rule)
        return _render_status_page("⌛ Media Expired", "This media link has expired and was purged.", 410)

    if rule["access_mode"] in ("only_me", "specific"):
        return _render_status_page("🔒 Private Telegram Media", "This media cannot be unlocked in a browser.", 403)

    post_data = await request.post()
    submitted_pw = (post_data.get("password") or "").strip()
    if rule["password_hash"]:
        client = (request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote or "?")[:64]
        throttle_key = f"{vid}|{client}"
        if vault_throttle.blocked(throttle_key):
            return _render_status_page("⏳ Too Many Attempts", "Please wait a few minutes before trying again.", 429)
        if not verify_vault_password(vid, submitted_pw, rule["password_hash"]):
            vault_throttle.record_failure(throttle_key)
            return _render_password_page(filename, "❌ Incorrect password. Please try again.")
        vault_throttle.clear(throttle_key)

    lock = get_lock(vid)
    set_seen = False
    async with lock:
        fresh = await get_vault(vid, media_data)
        if not fresh or fresh.get("revoked"):
            return _render_status_page("🗑️ Media Destroyed", "This media link was purged.", 410)
        if fresh["max_views"] > 0:
            seen_cookie = request.cookies.get(f"nm_seen_{vid}", "")
            already_seen = fresh["max_views"] > 1 and verify_cookie_token(seen_cookie, "seen", vid)
            if not already_seen:
                if fresh["view_count"] >= fresh["max_views"]:
                    await purge_vault_completely(vid, fresh)
                    return _render_status_page("🚫 View Limit Reached", f"Maximum views reached. Media purged.", 410)
                fresh["view_count"] += 1
                await save_vault(fresh)
                set_seen = fresh["max_views"] > 1
        else:
            fresh["view_count"] += 1
            await save_vault(fresh)

    return _render_media_response(filename, media_data, fresh, set_unlock=True, set_seen=set_seen)


async def is_web_stream_authorized(request: web.Request, filename: str, media_data: dict) -> bool:
    if not media_data or not media_data.get("fileId"):
        return False
    vid = media_data.get("vaultId") or filename
    rule = await get_vault(vid, media_data)
    if not rule or rule.get("revoked"):
        return False
    if rule["expires_at"] > 0 and time.time() > rule["expires_at"]:
        await purge_vault_completely(vid, rule)
        return False
    if rule["access_mode"] in ("only_me", "specific"):
        return False
    vt = request.query.get("vt", "")
    return verify_stream_token(vt, filename, vid)
