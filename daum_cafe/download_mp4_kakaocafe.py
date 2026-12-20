import argparse
import base64
import xml.etree.ElementTree as ET
from tempfile import TemporaryDirectory
from html import escape
from fractions import Fraction
from math import ceil
import json
import os
from contextvars import ContextVar
from datetime import datetime
import re
import subprocess
import sys
import time
from pathlib import Path
import stat
from urllib.parse import urljoin, urlsplit
import requests
import pyperclip
from bs4 import BeautifulSoup

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException, NoSuchFrameException, NoSuchWindowException, StaleElementReferenceException, TimeoutException, WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from webdriver_manager.chrome import ChromeDriverManager


# ==============================================================================
# 1. 카페 주소 HTML에서 동영상 제목 및 iframe URL 추출 Class
# ==============================================================================
class DaumCafeExtractor:
    def extract_videos_with_titles(self, html_content: str) -> list:
        soup = BeautifulSoup(html_content, 'html.parser')
        video_list = []

        # 게시글 본문 영역 탐색
        user_contents = soup.find(id="user_contents") or soup.find(id="bbs_contents") or soup

        # figure-video 태그 찾기
        video_divs = user_contents.find_all('div', class_='figure-video')

        for idx, div in enumerate(video_divs, 1):
            # iframe 또는 data-video-url 주소 추출
            iframe = div.find('iframe')
            video_url = None
            if iframe and iframe.get('src'):
                video_url = iframe['src']
            elif div.get('data-video-url'):
                video_url = div['data-video-url']

            if not video_url:
                continue

            # 바로 이전 <p> 태그에서 제목 추출
            title = None
            prev_node = div.find_previous_sibling()

            while prev_node:
                text = prev_node.get_text(strip=True).replace('\xa0', '').strip()
                if text:
                    title = text
                    break
                prev_node = prev_node.find_previous_sibling()

            if not title:
                title = f"동영상_{idx}"

            # 파일명으로 사용할 수 없는 특수문자 제거 및 정제
            clean_title = re.sub(r'^[<＜\s]+|[>＞\s]+$', '', title)
            clean_title = re.sub(r'[\/:*?"<>|]', '_', clean_title)

            video_list.append({
                "index": idx,
                "title": clean_title,
                "iframe_url": video_url
            })

        return video_list


CAFE_HOSTS = {"cafe.daum.net", "m.cafe.daum.net"}
KAKAO_AUTH_HOSTS = {"accounts.kakao.com"}
CAFE_AUTH_HOSTS = KAKAO_AUTH_HOSTS | {"logins.daum.net", "login.daum.net"}
CAFE_PROFILE_PATH = Path.home() / ".daum-cafe-video-chrome"
PLAYER_HOSTS = {"tv.kakao.com", "play-tv.kakao.com", "videofarm.daum.net", "tvpot.daum.net",
                "kakaotv.daum.net"}


def allowed_url(url, hosts):
    """카페 또는 동영상 호스트의 HTTPS 주소만 받아들인다."""
    try:
        parts = urlsplit(url)
        return (
            parts.scheme == "https" and parts.hostname in hosts
            and parts.username is None and parts.password is None
            and parts.port in (None, 443)
        )
    except ValueError:
        return False


def player_url_allowed(url):
    if not allowed_url(url, PLAYER_HOSTS):
        return False
    parts = urlsplit(url)
    # Daum Cafe now embeds the player on this exact host. Don't allow unrelated paths.
    return parts.hostname != "kakaotv.daum.net" or parts.path.startswith("/embed/")


def cafe_url(value):
    if not allowed_url(value, CAFE_HOSTS) or urlsplit(value).path in ("", "/"):
        raise argparse.ArgumentTypeError("다음 카페 게시글의 HTTPS 주소를 입력해 주세요.")
    return value


def new_cafe_browser(*, temporary_session=False):
    """카페 로그인만 전용 Chrome 프로필에서 유지한다."""
    options = Options()
    options.page_load_strategy = "eager"
    if not temporary_session:
        profile = CAFE_PROFILE_PATH
        profile.mkdir(mode=0o700, exist_ok=True)
        if not stat.S_ISDIR(profile.lstat().st_mode):
            raise OSError("카페 Chrome 프로필 경로가 안전한 디렉터리가 아닙니다.")
        profile.chmod(0o700)
        options.add_argument(f"--user-data-dir={profile}")
    options.add_experimental_option("prefs", {
        "credentials_enable_service": False,
        "profile.password_manager_enabled": False,
    })
    return webdriver.Chrome(service=Service(ChromeDriverManager().install()), options=options)


TOOL_DIR = Path(__file__).resolve().parent
LOG_DIR = TOOL_DIR / "logs"
DOWNLOAD_DIR = TOOL_DIR / "downloads"
_DIAGNOSTIC_FILE = ContextVar("diagnostic_file", default=None)


def ensure_output_dir(path):
    path.mkdir(mode=0o700, exist_ok=True)
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise OSError("로그 또는 다운로드 경로가 일반 폴더가 아닙니다.")


def open_diagnostic_log():
    prefix = Path(__file__).stem
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    ensure_output_dir(LOG_DIR)
    path = LOG_DIR / f"{prefix}_{timestamp}.log"
    # 새 파일만 생성하며 이미 존재하는 파일이나 심볼릭 링크는 열지 않는다.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return path, os.fdopen(fd, "w", encoding="utf-8", buffering=1)


def diagnostic(stage, **fields):
    """로그에는 상태 코드·개수만 기록하고 URL, 쿠키, 본문을 남기지 않는다."""
    entry = {"time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
             "stage": stage, **fields}
    line = "[진단] " + json.dumps(entry, ensure_ascii=False)
    print(line, file=sys.stderr, flush=True)
    stream = _DIAGNOSTIC_FILE.get()
    if stream is not None:
        try:
            print(line, file=stream, flush=True)
        except OSError:
            _DIAGNOSTIC_FILE.set(None)
            print("로그 파일에 더 이상 쓸 수 없습니다. 진단은 터미널에 계속 표시됩니다.",
                  file=sys.stderr, flush=True)


def cafe_page_kind(url):
    if allowed_url(url, CAFE_HOSTS):
        return "cafe"
    if allowed_url(url, CAFE_AUTH_HOSTS):
        return "login"
    return "other"


_DOM_TAGS = {
    "article", "body", "button", "div", "embed", "figure", "figcaption", "iframe",
    "main", "object", "p", "section", "source", "span", "video",
}
_DOM_CLASSES = {"figure-video", "video", "video-player", "kakao-tv", "kakaotv",
                "player", "embed", "attachment", "media"}
_DOM_IDS = {"cafe_main", "user_contents", "bbs_contents"}
_DOM_ATTRIBUTES = {"src", "srcdoc", "poster", "data-src", "data-video-url", "data-url",
                   "data-embed-url", "data-player", "data-video-id", "loading", "controls",
                   "allowfullscreen", "sandbox", "type"}


# Public names used only in diagnostics; this does not expand the download allowlist.
_DIAG_VIDEO_HOSTS = PLAYER_HOSTS | {
    "kakaotv.daum.net", "play-tv.daum.net", "player.daum.net", "video.daum.net",
    "vod.daum.net", "tv.daum.net", "www.youtube.com", "www.youtube-nocookie.com",
    "player.vimeo.com", "tv.naver.com", "serviceapi.nmv.naver.com",
}
_DIAG_VIDEO_FAMILIES = ("daum.net", "daumcdn.net", "kakao.com", "kakaocdn.net",
                        "youtube.com", "vimeo.com", "naver.com", "kakao.tv")


def _safe_video_address(raw, base):
    # Never include credentials, clip IDs, URL path/query/fragment, or unknown hostnames.
    try:
        url = urljoin(base, raw)
        parsed = urlsplit(url)
        host = parsed.hostname
        if parsed.username is not None or parsed.password is not None:
            return {"kind": "embedded_credentials"}
        if parsed.scheme not in {"http", "https"} or not host:
            return {"kind": parsed.scheme if parsed.scheme in {"blob", "data"} else "not_http"}
        family = next((root for root in _DIAG_VIDEO_FAMILIES
                       if host == root or host.endswith("." + root)), "other")
        path = parsed.path.lower()
        route = ("embedded_player" if path.startswith("/embed/") else
                 "hls" if path.endswith(".m3u8") else
                 "dash" if path.endswith(".mpd") else
                 "mp4" if path.endswith(".mp4") else "other")
        return {"scheme": parsed.scheme, "family": family,
                "host": host if host in _DIAG_VIDEO_HOSTS else None, "route_kind": route,
                "accepted": player_url_allowed(url)}
    except ValueError:
        return {"kind": "invalid_url"}


def _video_address_diagnostics(soup, base):
    rows = []
    for figure in soup.select(".figure-video")[:20]:
        addresses = {}
        iframe = figure.find("iframe")
        for key, value in (("iframe_src", iframe.get("src") if iframe else None),
                           ("data_video_url", figure.get("data-video-url"))):
            if value:
                addresses[key] = _safe_video_address(value, base)
        rows.append(addresses)
    return rows


def _safe_dom_structure(soup, base):
    """진단에 필요한 구조만 새로 만든다. 원문에서 문자열 값을 복사하지 않는다."""
    groups = (
        soup.select(".figure-video, video, source, embed, object, [data-video-url], [data-embed-url]"),
        soup.find_all("iframe"),
    )
    candidates = []
    seen = set()
    for group in groups:
        for el in group:
            if id(el) not in seen:
                candidates.append(el)
                seen.add(id(el))

    def node_shape(node):
        classes = set(node.get("class", []))
        anchor = node.get("id") or node.get("name")
        return {
            "tag": node.name if node.name in _DOM_TAGS else "other",
            "marker": anchor if anchor in _DOM_IDS else None,
            "classes": sorted(classes & _DOM_CLASSES),
            "other_class_count": len(classes - _DOM_CLASSES),
        }

    def source_kind(element):
        raw = next((element.get(key) for key in ("src", "data-src", "data-video-url", "data-embed-url")
                    if element.get(key)), "")
        if not raw:
            return "none"
        try:
            if urlsplit(raw).scheme in {"blob", "data"}:
                return "inline"
            resolved = urljoin(base, raw)
        except ValueError:
            return "other"
        if player_url_allowed(resolved):
            return "kakao_player"
        if allowed_url(resolved, CAFE_HOSTS):
            return "cafe"
        return "other"

    return {
        "total": len(candidates),
        "nodes": [{
            **node_shape(el),
            "ancestors": [node_shape(parent) for parent in list(el.parents)[:4]],
            "attributes_present": sorted(set(el.attrs) & _DOM_ATTRIBUTES),
            "source_kind": source_kind(el),
            "inert_container": next((p.name for p in el.parents if p.name in {"noscript", "template"}), None),
        } for el in candidates[:20]],
    }


_HTML_TAGS = _DOM_TAGS | {
    "a", "aside", "br", "fieldset", "footer", "form", "h1", "h2", "h3", "header",
    "img", "input", "label", "legend", "li", "nav", "noscript", "ol", "select", "strong",
    "template", "textarea", "ul",
}
_HTML_CLASSES = _DOM_CLASSES | {
    "account_list", "btn_account", "btn_g", "btn_login", "btn_select", "cont_login",
    "inner_tit", "item_account", "link_account", "list_account", "tit_g", "txt_account",
    "wrap_account", "wrap_login",
}
_HTML_ENUMS = {
    "role": {"alert", "button", "dialog", "heading", "link", "list", "listitem", "main",
             "menuitem", "region", "status", "textbox"},
    "type": {"button", "checkbox", "email", "hidden", "password", "radio", "submit", "text"},
}
_HTML_UI_TEXT = {"로그인", "새로운 계정으로 로그인", "다른 계정으로 로그인", "재생", "계정 선택",
                 "로그인할 카카오계정 선택", "카카오계정을 선택해 주세요", "확인", "취소"}


def _masked_html(soup):
    """원문을 기록하지 않고, 확인된 UI 표현으로만 HTML을 재구성한다."""
    remaining = 220

    def emit(node, depth):
        nonlocal remaining
        if remaining <= 0 or depth > 18 or node.name in {"script", "style", "meta", "link", "head"}:
            return ""
        remaining -= 1
        tag = node.name if node.name in _HTML_TAGS else "div"
        attrs = {}
        if node.get("id") in _DOM_IDS:
            attrs["id"] = node["id"]
        classes = set(node.get("class", []))
        known = classes & _HTML_CLASSES
        if known:
            attrs["class"] = " ".join(sorted(known))
        if classes - known:
            attrs["data-other-classes"] = str(len(classes - known))
        for key, values in _HTML_ENUMS.items():
            if node.get(key) in values:
                attrs[key] = node[key]
        for key in ("src", "href", "action", "srcdoc", "value", "data-video-url", "data-src"):
            if node.has_attr(key):
                attrs[key] = "[masked]"
        children = [child for child in node.children if getattr(child, "name", None)]
        inner = "".join(emit(child, depth + 1) for child in children)
        if not children and tag in {"a", "button", "h1", "h2", "h3", "strong", "span", "label"}:
            label = " ".join(node.get_text(" ", strip=True).split())
            if label in _HTML_UI_TEXT:
                inner = escape(label)
            elif ACCOUNT_EMAIL.search(label):
                inner = "[계정 정보 숨김]"
            elif label:
                inner = "[텍스트 숨김]"
        opening = "<" + tag + "".join(f' {key}="{escape(value, quote=True)}"'
                                       for key, value in attrs.items()) + ">"
        if tag in {"br", "embed", "img", "input", "source"}:
            return opening
        return opening + inner + f"</{tag}>"

    root = soup.body or soup
    html = emit(root, 0)
    return html + ("<!-- 구조 일부 생략 -->" if remaining <= 0 else "")


def _debug_auth_html(browser, step, enabled, *, hosts=CAFE_AUTH_HOSTS, location="login_window"):
    if not enabled:
        return
    try:
        browser.switch_to.default_content()
        if not allowed_url(browser.current_url, hosts):
            return
        diagnostic("html_snapshot", step=step, location=location,
                   masked_html=_masked_html(BeautifulSoup(browser.page_source, "html.parser")))
    except WebDriverException as exc:
        diagnostic("html_snapshot", step=step, result="unavailable", error=type(exc).__name__)


def _visible_cafe_videos(driver, extractor, snapshot=None, *, debug_dom=False):
    if snapshot is not None:
        snapshot.clear()
        snapshot.update(page=cafe_page_kind(driver.current_url), documents=[],
                        body_frames=0, cafe_frames=0, skipped_frames=0)
    if not allowed_url(driver.current_url, CAFE_HOSTS):
        return []

    def extract_document(location):
        base = driver.execute_script("return document.baseURI;")
        html = driver.page_source
        candidates = extractor.extract_videos_with_titles(html)
        found = []
        for item in candidates:
            player = urljoin(base, item["iframe_url"])
            if player_url_allowed(player):
                found.append({**item, "index": len(found) + 1, "iframe_url": player})
        if snapshot is not None:
            soup = BeautifulSoup(html, "html.parser")
            figures = soup.select(".figure-video")
            snapshot["documents"].append({
                "location": location,
                "body": bool(soup.select_one("#user_contents, #bbs_contents")),
                "figure_video": len(figures),
                "video_tags": len(soup.select("video")),
                "iframes": len(soup.find_all("iframe")),
                "lazy_iframes": len(soup.select("iframe[data-src]")),
                "player_iframes": sum(
                    player_url_allowed(urljoin(base, f.get("src") or f.get("data-src") or ""))
                    for f in soup.select("iframe")
                ),
                "parser_candidates": len(candidates),
                "accepted_players": len(found),
                **({"dom_structure": _safe_dom_structure(soup, base),
                    "masked_html": _masked_html(soup),
                    "video_addresses": _video_address_diagnostics(soup, base)} if debug_dom else {}),
            })
        return found, base

    remaining_frames = 12

    def visit(location, depth):
        nonlocal remaining_frames
        found, base = extract_document(location)
        if found or depth >= 3 or remaining_frames <= 0:
            return found
        frames = driver.find_elements(By.CSS_SELECTOR, "iframe")
        details = None
        if snapshot is not None and debug_dom:
            details = snapshot["documents"][-1]
            details["live_iframes"] = len(frames)
            details["frame_checks"] = []
        for index, frame in enumerate(frames, 1):
            if remaining_frames <= 0:
                break
            remaining_frames -= 1
            entered = False
            check = {"index": index}
            if details is not None:
                details["frame_checks"].append(check)
            try:
                named = (frame.get_dom_attribute("id") == "cafe_main" or
                         frame.get_dom_attribute("name") == "cafe_main")
                if named and snapshot is not None:
                    snapshot["body_frames"] += 1
                # Selenium resolves the src property to an absolute URL.
                src = frame.get_property("src") or ""
                if not src:
                    declared = frame.get_dom_attribute("src")
                    if declared:
                        src = urljoin(base, declared)
                check["declared"] = "none" if not src else cafe_page_kind(src)
                if not allowed_url(src, CAFE_HOSTS) and not (named and not src):
                    check["result"] = "source_not_cafe" if src else "source_missing"
                    if snapshot is not None:
                        snapshot["skipped_frames"] += 1
                    continue
                driver.switch_to.frame(frame)
                entered = True
                # A declared Cafe URL can redirect: do not read the new origin's DOM.
                active = driver.execute_script("return location.href;")
                check["active"] = "blank" if active == "about:blank" else cafe_page_kind(active)
                if not allowed_url(active, CAFE_HOSTS):
                    check["result"] = "not_loaded" if active == "about:blank" else "navigated_away"
                    if snapshot is not None:
                        snapshot["skipped_frames"] += 1
                    continue
                check["result"] = "scanned"
                if snapshot is not None:
                    snapshot["cafe_frames"] += 1
                label = "cafe_main" if named else f"iframe[{index}]"
                found = visit(f"{location}/{label}", depth + 1)
                if found:
                    return found
            except (NoSuchFrameException, StaleElementReferenceException):
                check["result"] = "frame_replaced"
                if snapshot is not None:
                    snapshot["skipped_frames"] += 1
            finally:
                if entered:
                    driver.switch_to.parent_frame()
        return []

    driver.switch_to.default_content()
    try:
        return visit("top", 0)
    finally:
        driver.switch_to.default_content()



class CafeLoginIncomplete(Exception):
    pass


CAFE_LOGIN_LABELS = {"로그인", "카카오로그인", "카카오계정으로로그인", "카카오계정로그인"}
ACCOUNT_CHOOSER_HEADINGS = {
    "계정선택", "카카오계정선택", "계정을선택해주세요", "카카오계정을선택해주세요",
    "로그인할계정을선택해주세요", "로그인할카카오계정을선택해주세요",
    "로그인할카카오계정선택",
}
ACCOUNT_EMAIL = re.compile(r"[\w.+*•-]+@[\w.-]+\.[a-zA-Z]{2,}")


def _compact(text):
    return re.sub(r"[\s.!]", "", text).casefold()


def _visible_elements(driver, kind, selector):
    return [el for el in driver.find_elements(kind, selector) if el.is_displayed()]


def _cafe_login_control(driver, base):
    # 이 함수는 현재 문서가 다음 카페로 확인된 뒤에만 호출된다.
    controls = _visible_elements(driver, By.CSS_SELECTOR, "a, button, [role='button']")
    matches = [el for el in controls if el.is_enabled() and
               _compact(el.text or el.get_dom_attribute("aria-label") or "") in CAFE_LOGIN_LABELS]
    if len(matches) != 1:
        return None
    href = matches[0].get_dom_attribute("href")
    if href and href.strip().casefold() not in {"javascript:;", "javascript:void(0)", "javascript:void(0);"}:
        target = urljoin(base, href)
        kakao_authorize = (allowed_url(target, {"kauth.kakao.com"})
                           and urlsplit(target).path == "/oauth/authorize")
        if not allowed_url(target, CAFE_HOSTS | CAFE_AUTH_HOSTS) and not kakao_authorize:
            return None
    return matches[0]


def _cafe_login_button(driver, *, click=False):
    if cafe_page_kind(driver.current_url) != "cafe":
        return False
    remaining_frames = 12

    def visit(base, depth):
        nonlocal remaining_frames
        try:
            control = _cafe_login_control(driver, base)
            if control is not None:
                if click:
                    control.click()
                return True
        except StaleElementReferenceException:
            return False
        if depth >= 3:
            return False
        for frame in driver.find_elements(By.CSS_SELECTOR, "iframe"):
            if remaining_frames <= 0:
                break
            remaining_frames -= 1
            entered = False
            try:
                src = frame.get_property("src") or frame.get_dom_attribute("src") or ""
                if not src or not allowed_url(urljoin(base, src), CAFE_HOSTS):
                    continue
                driver.switch_to.frame(frame)
                entered = True
                active = driver.execute_script("return location.href;")
                # 실제 이동 후에도 다음 카페임을 확인한 문서에서만 버튼을 찾는다.
                if allowed_url(active, CAFE_HOSTS) and visit(active, depth + 1):
                    return True
            except (NoSuchFrameException, StaleElementReferenceException):
                continue
            finally:
                if entered:
                    driver.switch_to.parent_frame()
        return False

    driver.switch_to.default_content()
    try:
        return visit(driver.current_url, 0)
    finally:
        driver.switch_to.default_content()



def _find_auth_window(driver, original_tab, previous_handles):
    # 클릭으로 생긴 새 창만 검사한다. 다른 기존 탭이나 사이트는 건드리지 않는다.
    for handle in [h for h in driver.window_handles if h not in previous_handles] + [original_tab]:
        try:
            driver.switch_to.window(handle)
            if cafe_page_kind(driver.current_url) == "login":
                return handle
        except NoSuchWindowException:
            continue
    return False


def _single_kakao_account(driver):
    # 카카오의 간편로그인 화면에서 저장된 계정 행 하나가 확인될 때만 선택한다.
    url = driver.current_url
    if not allowed_url(url, KAKAO_AUTH_HOSTS) or urlsplit(url).path.rstrip("/") != "/login/simple":
        return None
    if _visible_elements(driver, By.CSS_SELECTOR, "input[type='password']"):
        return None
    headings = _visible_elements(
        driver, By.CSS_SELECTOR, "h1, h2, h3, [role='heading'], strong, .tit_g"
    )
    if not any(_compact(el.text) in ACCOUNT_CHOOSER_HEADINGS for el in headings):
        return None
    controls = _visible_elements(
        driver, By.CSS_SELECTOR, "button, a, [role='button'], [role='link'], [tabindex='0']"
    )
    exclude = ("다른계정", "새로운계정", "동의", "로그아웃", "계정삭제", "계정제거", "삭제", "제거")
    accounts = []
    for el in controls:
        # 인접한 × 삭제 버튼이 동일한 계정 ID나 aria-label을 갖더라도
        # 계정 주소가 실제 행의 표시 텍스트에 들어 있는 경우만 선택한다.
        if not el.is_enabled() or not ACCOUNT_EMAIL.search(el.text):
            continue
        label = _compact(" ".join((el.text, el.get_dom_attribute("aria-label") or "",
                                   el.get_dom_attribute("title") or "")))
        if not any(word in label for word in exclude):
            accounts.append(el)
    return accounts[0] if len(accounts) == 1 else None



def read_cafe_url(url, *, temporary_session=False, browser_factory=None,
                  confirm=None, wait_seconds=10, debug_dom=False):
    """카페에서 필요할 때만 로그인하고 최초 게시글에서 계속한다."""
    url = cafe_url(url)
    stage = "chrome_start"
    browser = None
    snapshot = {}
    requires_login = object()

    def scan(driver):
        found = _visible_cafe_videos(driver, extractor, snapshot, debug_dom=debug_dom)
        return requires_login if snapshot.get("page") == "login" else found

    try:
        browser = (browser_factory or new_cafe_browser)(temporary_session=temporary_session)
        stage = "article_open"
        browser.set_page_load_timeout(30)
        original_tab = browser.current_window_handle
        browser.get(url)
        extractor = DaumCafeExtractor()
        stage = "initial_scan"
        try:
            outcome = WebDriverWait(browser, wait_seconds).until(scan)
        except TimeoutException:
            diagnostic(stage, **snapshot)
            documents = snapshot.get("documents", [])
            has_post = any(row["body"] or row["video_tags"] or row["player_iframes"] or row["figure_video"]
                           for row in documents)
            if has_post or snapshot.get("page") != "cafe":
                raise
            if not _cafe_login_button(browser):
                diagnostic("login_window", result="cafe_button_not_found")
                raise
            outcome = requires_login

        if outcome is not requires_login:
            if debug_dom:
                diagnostic("initial_scan", **snapshot)
            return outcome

        stage = "login_window"
        previous_handles = set(browser.window_handles)
        from_cafe_button = snapshot.get("page") == "cafe"
        if from_cafe_button:
            if not _cafe_login_button(browser, click=True):
                raise CafeLoginIncomplete()
            diagnostic(stage, route="cafe_button")
        else:
            diagnostic(stage, route="redirect")
        try:
            auth_tab = WebDriverWait(browser, min(wait_seconds, 10)).until(
                lambda driver: _find_auth_window(driver, original_tab, previous_handles)
            )
        except TimeoutException:
            auth_tab = None

        diagnostic(stage, result="verified_auth_window" if auth_tab is not None else "auth_window_not_found")
        auto_completed = False
        if auth_tab is not None:
            _debug_auth_html(browser, "login_window", debug_dom)
            stage = "account_selection"
            try:
                choice = WebDriverWait(browser, min(wait_seconds, 4)).until(_single_kakao_account)
            except TimeoutException:
                choice = None
            if choice is None:
                diagnostic(stage, result="no_single_verified_account")
                _debug_auth_html(browser, "account_not_selected", debug_dom)
            else:
                try:
                    _debug_auth_html(browser, "before_account_click", debug_dom)
                    choice.click()
                    diagnostic(stage, result="selected_single_account")

                    def returned(driver):
                        if auth_tab not in driver.window_handles:
                            return True
                        driver.switch_to.window(auth_tab)
                        return cafe_page_kind(driver.current_url) == "cafe"

                    auto_completed = WebDriverWait(browser, min(wait_seconds, 8)).until(returned)
                except NoSuchWindowException:
                    auto_completed = auth_tab not in browser.window_handles
                except (TimeoutException, StaleElementReferenceException):
                    pass
        if not auto_completed:
            stage = "manual_confirmation"
            diagnostic(stage, result="user_action_required")
            _debug_auth_html(browser, "manual_confirmation", debug_dom)
            (confirm or input)(
                "Chrome의 카카오 로그인 창에서 직접 로그인 또는 계정 선택을 마친 후 Enter: "
            )

        stage = "article_reopen"
        browser.switch_to.window(original_tab)
        if auto_completed or from_cafe_button or browser.current_url != url:
            diagnostic(stage, page=cafe_page_kind(browser.current_url))
            browser.get(url)
        stage = "confirmed_scan"
        snapshot.clear()
        outcome = WebDriverWait(browser, wait_seconds).until(scan)
        if outcome is requires_login:
            raise CafeLoginIncomplete()
        if debug_dom:
            diagnostic("confirmed_scan", **snapshot)
        return outcome
    except (WebDriverException, OSError, CafeLoginIncomplete) as exc:
        if not (stage == "initial_scan" and isinstance(exc, TimeoutException)):
            diagnostic(stage, error=type(exc).__name__,
                       **(snapshot if stage == "confirmed_scan" else {}))
        raise
    finally:
        if browser is not None:
            browser.quit()


# ==============================================================================
# 2. Selenium을 이용해 iframe URL에서 MPD 네트워크 주소 추출하는 Class
# ==============================================================================
def _dash_manifest_kind(body):
    if not isinstance(body, bytes) or len(body) > 1024 * 1024:
        return "invalid_manifest"
    try:
        # DASH manifests are UTF-8 here; fail closed on DTDs, entities and other encodings.
        xml = body.decode("utf-8-sig")
        if "<!DOCTYPE" in xml.upper() or "<!ENTITY" in xml.upper() or "\0" in xml:
            return "invalid_manifest"
        root = ET.fromstring(xml)
    except (ValueError, ET.ParseError):
        return "invalid_manifest"
    if root.tag.rsplit("}", 1)[-1] != "MPD":
        return "invalid_manifest"
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1].casefold()
        attrs = {key.rsplit("}", 1)[-1].casefold() for key in element.attrib}
        if tag in {"contentprotection", "pssh", "license", "laurl", "pro"} or attrs & {"default_kid", "encrypted"}:
            return "protected_stream"
        if any(key.startswith("{http://www.w3.org/1999/xlink}") for key in element.attrib):
            return "external_manifest_reference"
    if root.get("type", "static").casefold() != "static":
        return "live_manifest"
    return "clear"


class MpdUrlFinder:
    def __init__(self):
        chrome_options = Options()
        chrome_options.add_argument("--headless")  # 창을 띄우지 않는 모드
        chrome_options.add_argument("--mute-audio")
        chrome_options.set_capability("goog:loggingPrefs", {"performance": "ALL"})

        self.driver = webdriver.Chrome(
            service=Service(ChromeDriverManager().install()),
            options=chrome_options
        )

    @staticmethod
    def _play(driver):
        if not player_url_allowed(driver.current_url):
            return False
        if driver.execute_script(
            "return Array.from(document.querySelectorAll('video')).some(v => !v.paused && !v.ended);"
        ):
            return "already_playing"
        controls = _visible_elements(driver, By.CSS_SELECTOR, "button, [role='button']")
        # A nested role=button wrapper can duplicate the real button; prefer the native one.
        matches = [el for el in controls if el.is_enabled() and any(
            _compact(label or "") in {"재생", "동영상재생", "play", "playvideo"}
            for label in (el.text, el.get_dom_attribute("aria-label"), el.get_dom_attribute("title"))
        )]
        native = [el for el in matches if el.tag_name == "button"]
        choices = native or matches
        if len(choices) != 1:
            return False
        try:
            choices[0].click()
        except (StaleElementReferenceException, ElementClickInterceptedException):
            return False
        return "clicked"

    def find_mpd_url(self, iframe_url: str, *, debug_dom=False, wait_seconds=10) -> tuple:
        """재생 후 브라우저가 정상 수신한 비보호 DASH 응답을 확인한다."""
        print("  🔍 MPD 스트리밍 주소 탐색 중...")
        self.manifest_body = None
        self.driver.get("about:blank")  # 직전 재생기를 종료한 뒤 남은 요청을 비운다.
        self.driver.get_log("performance")
        self.driver.get(iframe_url)
        formats = set()
        statuses = set()
        refused = set()
        pending = {}
        checked = set()
        manifest_issues = set()

        def poll(driver):
            feed = driver.get_log("performance")
            for entry in feed:
                try:
                    message = json.loads(entry["message"])["message"]
                    method = message["method"]
                    if method == "Network.requestWillBeSent":
                        raw = message["params"]["request"]["url"]
                        status = None
                    elif method == "Network.responseReceived":
                        response = message["params"]["response"]
                        raw, status = response["url"], int(response["status"])
                    else:
                        continue
                    parts = urlsplit(raw)
                    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
                        continue
                    name = parts.path.rsplit("/", 1)[-1].lower()
                    kind = next((kind for suffix, kind in
                                 ((".mpd", "dash"), (".m3u8", "hls"), (".mp4", "mp4"))
                                 if name.endswith(suffix)), None)
                    if not kind:
                        continue
                    formats.add(kind)
                    if status is not None:
                        statuses.add(status)
                    if kind == "dash" and status in {401, 403}:
                        refused.add(raw)
                    if kind == "dash" and status is not None and 200 <= status < 300:
                        request_id = message["params"].get("requestId")
                        if request_id:
                            pending[request_id] = raw
                except (KeyError, TypeError, ValueError):
                    continue
            for request_id, raw in pending.items():
                if raw in refused or request_id in checked:
                    continue
                try:
                    reply = driver.execute_cdp_cmd("Network.getResponseBody", {"requestId": request_id})
                    body = (base64.b64decode(reply["body"], validate=True) if reply.get("base64Encoded")
                            else reply["body"].encode("utf-8"))
                except WebDriverException:
                    continue  # 응답 본문 수신 전에 조회되면 다음 주기에서 재확인한다.
                except (KeyError, TypeError, ValueError, AttributeError):
                    checked.add(request_id)
                    manifest_issues.add("invalid_manifest")
                    continue
                checked.add(request_id)
                kind = _dash_manifest_kind(body)
                if kind == "clear":
                    self.manifest_body = body
                    return raw
                manifest_issues.add(kind)
            return False

        _debug_auth_html(self.driver, "player_open", debug_dom,
                         hosts=PLAYER_HOSTS, location="player_window")
        mpd_url = poll(self.driver)
        if not mpd_url and not refused:
            try:
                action = WebDriverWait(self.driver, min(wait_seconds, 4), poll_frequency=0.25).until(
                    self._play
                )
            except TimeoutException:
                action = "button_unavailable"
            diagnostic("player_play", result=action)
            try:
                mpd_url = WebDriverWait(
                    self.driver, wait_seconds, poll_frequency=0.25
                ).until(lambda driver: poll(driver) or ("refused" if refused else False))
            except TimeoutException:
                mpd_url = None
            if mpd_url == "refused":
                mpd_url = None
            _debug_auth_html(self.driver, "after_play", debug_dom,
                             hosts=PLAYER_HOSTS, location="player_window")

        if not mpd_url and pending.keys() - checked:
            manifest_issues.add("response_body_unavailable")
        diagnostic("media_observation", formats=sorted(formats), http_statuses=sorted(statuses),
                   manifest_issues=sorted(manifest_issues),
                   result="manifest_found" if mpd_url else "access_denied" if refused else
                   "protected_stream" if "protected_stream" in manifest_issues else "unsupported_or_missing")
        if not mpd_url:
            return None, {}, []
        if urlsplit(mpd_url).path.rsplit("/", 1)[-1].lower() != "adaptive.mpd":
            return mpd_url, {}, []
        cookies = self.driver.get_cookies()
        user_agent = self.driver.execute_script("return navigator.userAgent;")
        return mpd_url, {"User-Agent": user_agent}, cookies

    def close(self):
        self.driver.quit()


# ==============================================================================
# 3. Target URL(MPD)을 통해 동영상을 다운로드하고 합성하는 Class
# ==============================================================================
def _ffmpeg_failure(stderr):
    """Keep only structured categories. FFmpeg stderr may contain signed player URLs."""
    text = (stderr or b"").decode("utf-8", "replace") if not isinstance(stderr, str) else stderr
    statuses = sorted({int(code) for code in re.findall(
        r"(?i)\b(?:http(?:/\d(?:\.\d)?)?(?:\s+error)?|server returned)\s+([45]\d\d)\b", text
    )})
    message = text.casefold()
    if 401 in statuses or 403 in statuses or "forbidden" in message or "unauthorized" in message:
        kind = "access_denied"
    elif statuses or re.search(r"\b(?:server returned|http error)\s+[45]xx\b", message):
        kind = "http_error"
    elif "not on whitelist" in message or "protocol not found" in message:
        kind = "protocol_unavailable"
    elif any(needle in message for needle in ("certificate", "tls handshake", "ssl error")):
        kind = "tls_error"
    elif "invalid data" in message or "invalid manifest" in message:
        kind = "invalid_media"
    elif "matches no streams" in message or "could not find codec parameters" in message:
        kind = "stream_unavailable"
    elif "no such file or directory" in message:
        kind = "path_not_found"
    elif "permission denied" in message:
        kind = "permission_denied"
    elif "timed out" in message:
        kind = "timeout"
    else:
        kind = "unknown"
    return {"reason": kind, "http_statuses": statuses}


_MAX_DASH_SEGMENTS = 12000
_DASH_CDN_DOMAINS = ("daum.net", "daumcdn.net", "kakao.com", "kakaocdn.net")
_DASH_TOKEN = re.compile(r"\$\$|\$(RepresentationID|Number|Time|Bandwidth)(?:%0([1-9]\d?)d)?\$")


def _dash_duration(value):
    match = re.fullmatch(r"P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?", value or "")
    if not match or not any(match.groups()):
        return None
    days, hours, minutes, seconds = (Fraction(v or 0) for v in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _dash_child(node, tag):
    return next((child for child in node if child.tag.rsplit("}", 1)[-1] == tag), None)


def _dash_children(node, tag):
    return [child for child in node if child.tag.rsplit("}", 1)[-1] == tag]


def _dash_media_url(base, value, manifest_host):
    url = urljoin(base, value)
    decoded = urlsplit(url)
    host = decoded.hostname or ""
    trusted = host == manifest_host or any(
        host == parent or host.endswith("." + parent) for parent in _DASH_CDN_DOMAINS
    )
    if (not trusted or decoded.scheme != "https" or decoded.username is not None
            or decoded.password is not None or decoded.port not in (None, 443)
            or "\\" in url or any(ord(c) < 32 for c in url)):
        raise ValueError("unsupported_segment_origin")
    return url


def _dash_template_url(value, variables, base, host):
    cursor = 0
    chunks = []
    for match in _DASH_TOKEN.finditer(value):
        literal = value[cursor:match.start()]
        if "$" in literal:
            raise ValueError("unsupported_template_token")
        chunks.append(literal)
        var, width = match.groups()
        if var is None:
            chunks.append("$")
        else:
            item = variables.get(var)
            if item is None:
                raise ValueError("missing_template_value")
            chunks.append(f"{int(item):0{int(width)}d}" if width else str(item))
        cursor = match.end()
    if "$" in value[cursor:]:
        raise ValueError("unsupported_template_token")
    chunks.append(value[cursor:])
    return _dash_media_url(base, "".join(chunks), host)


def _dash_segment_times(timeline, options, length):
    scale = int(options.get("timescale", "1"))
    offset = int(options.get("presentationTimeOffset", "0"))
    if scale <= 0:
        raise ValueError("invalid_timescale")
    if timeline is None:
        duration = int(options.get("duration", "0"))
        if duration <= 0 or length is None:
            raise ValueError("missing_segment_duration")
        count = ceil(length * scale / duration)
        if not 0 < count <= _MAX_DASH_SEGMENTS:
            raise ValueError("unsupported_segment_count")
        return [offset + i * duration for i in range(count)]

    entries = _dash_children(timeline, "S")
    times = []
    current = 0
    for idx, entry in enumerate(entries):
        current = int(entry.get("t", current))
        duration = int(entry.get("d", "0"))
        repeat = int(entry.get("r", "0"))
        if duration <= 0 or repeat < -1:
            raise ValueError("invalid_segment_timeline")
        if repeat == -1:
            next_t = entries[idx + 1].get("t") if idx + 1 < len(entries) else None
            stop = int(next_t) if next_t is not None else offset + length * scale if length is not None else None
            if stop is None or stop <= current:
                raise ValueError("unbounded_segment_timeline")
            repeat = ceil((stop - current) / duration) - 1
        count = repeat + 1
        if len(times) + count > _MAX_DASH_SEGMENTS:
            raise ValueError("unsupported_segment_count")
        times.extend(current + i * duration for i in range(count))
        current += duration * count
    if not times:
        raise ValueError("empty_segment_timeline")
    return times


def _dash_download_plan(body, url):
    if _dash_manifest_kind(body) != "clear":
        raise ValueError("manifest_not_clear")
    root = ET.fromstring(body)
    periods = _dash_children(root, "Period")
    if len(periods) != 1:
        raise ValueError("unsupported_period_count")
    period = periods[0]
    length = _dash_duration(period.get("duration") or root.get("mediaPresentationDuration"))
    host = urlsplit(url).hostname

    def extend(base, node):
        child = _dash_child(node, "BaseURL")
        return _dash_media_url(base, child.text.strip(), host) if child is not None and child.text else base

    base = extend(extend(url, root), period)
    reps = {"video": [], "audio": []}
    seen = set()
    for adaptation in _dash_children(period, "AdaptationSet"):
        for rep in _dash_children(adaptation, "Representation"):
            mime = rep.get("mimeType") or adaptation.get("mimeType") or ""
            kind = (rep.get("contentType") or adaptation.get("contentType") or mime.split("/")[0]).lower()
            if not kind:
                codec = (rep.get("codecs") or adaptation.get("codecs") or "").lower()
                if codec.startswith(("avc", "hev", "hvc", "av01", "vp09")):
                    kind = "video"
                elif codec.startswith(("mp4a", "opus", "ac-3", "ec-3")):
                    kind = "audio"
            if kind not in reps:
                continue
            seen.add(kind)
            if mime and mime not in {"video/mp4", "audio/mp4", "application/mp4"}:
                continue
            opts = {}
            timeline = None
            for level in (period, adaptation, rep):
                template = _dash_child(level, "SegmentTemplate")
                if template is not None:
                    opts.update(template.attrib)
                    override = _dash_child(template, "SegmentTimeline")
                    if override is not None:
                        timeline = override
            if opts.get("initialization") and opts.get("media"):
                reps[kind].append((int(rep.get("bandwidth", "0")), adaptation, rep, opts, timeline))

    tracks = []
    for kind in ("video", "audio"):
        if not reps[kind]:
            if kind == "video" or kind in seen:
                raise ValueError("unsupported_track")
            continue
        bandwidth, adaptation, rep, opts, timeline = max(reps[kind], key=lambda row: row[0])
        rep_base = extend(extend(base, adaptation), rep)
        number = int(opts.get("startNumber", "1"))
        variables = {"RepresentationID": rep.get("id"), "Bandwidth": bandwidth}
        times = _dash_segment_times(timeline, opts, length)
        init = _dash_template_url(opts["initialization"], {**variables, "Number": number, "Time": times[0]},
                                  rep_base, host)
        segments = [_dash_template_url(opts["media"], {**variables, "Number": number + idx, "Time": point},
                                       rep_base, host) for idx, point in enumerate(times)]
        tracks.append((kind, init, segments))
    return tracks


class StandardDashDownloader:
    """Download clear, discrete media fragments in Python; FFmpeg only reads local tracks."""

    def __init__(self, url, output_filename, *, manifest_body=None):
        self.url = url
        self.manifest_body = manifest_body
        self.output_filename = Path(output_filename)

    @staticmethod
    def _write_track(session, track, destination):
        kind, init, segments = track
        total_bytes = 0
        with destination.open("wb") as stream:
            for index, url in enumerate([init, *segments]):
                with session.get(url, stream=True, timeout=(10, 45), allow_redirects=False) as response:
                    if response.status_code != 200:
                        diagnostic("dash_segment", track=kind, index=index, http_status=response.status_code)
                        return False
                    if "text/html" in response.headers.get("Content-Type", "").lower():
                        diagnostic("dash_segment", track=kind, index=index, result="not_media")
                        return False
                    size = 0
                    for chunk in response.iter_content(128 * 1024):
                        size += len(chunk)
                        total_bytes += len(chunk)
                        if total_bytes > 4 * 1024**3:
                            diagnostic("dash_segment", track=kind, result="track_size_limit")
                            return False
                        stream.write(chunk)
                    if not size:
                        diagnostic("dash_segment", track=kind, index=index, result="empty_response")
                        return False
        diagnostic("dash_track", track=kind, segments=len(segments), result="saved")
        return True

    def download(self):
        try:
            tracks = _dash_download_plan(self.manifest_body, self.url)
        except (ValueError, ArithmeticError) as exc:
            reason = str(exc)
            if reason not in {"manifest_not_clear", "unsupported_period_count", "unsupported_track",
                              "unsupported_segment_origin", "unsupported_template_token", "missing_template_value",
                              "invalid_timescale", "missing_segment_duration", "unsupported_segment_count",
                              "invalid_segment_timeline", "unbounded_segment_timeline", "empty_segment_timeline"}:
                reason = "invalid_manifest_values"
            diagnostic("dash_export", result="unsupported_manifest", reason=reason,
                       manifest_shape=_dash_shape(self.manifest_body))
            return False
        with TemporaryDirectory(prefix="daum-dash-", dir=self.output_filename.parent) as directory:
            work = Path(directory)
            arguments = []
            with requests.Session() as session:
                session.trust_env = False  # 브라우저 쿠키나 사용자 netrc 인증을 가져오지 않는다.
                for track in tracks:
                    part = work / f"{track[0]}.mp4"
                    if not self._write_track(session, track, part):
                        return False
                    arguments.extend(("-i", str(part)))
            merged = work / "merged.mp4"
            mapping = ["-map", "0:v:0"] + (["-map", "1:a:0"] if len(tracks) == 2 else [])
            try:
                result = subprocess.run(
                    ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "warning", "-y",
                     "-protocol_whitelist", "file", *arguments, *mapping, "-c", "copy", str(merged)],
                    check=False, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=900,
                )
            except FileNotFoundError as exc:
                if exc.filename != "ffmpeg":
                    raise
                diagnostic("dash_export", result="ffmpeg_failed", reason="ffmpeg_not_found")
                return False
            if result.returncode != 0 or not merged.is_file() or not merged.stat().st_size:
                details = _ffmpeg_failure(result.stderr)
                diagnostic("dash_export", result="ffmpeg_failed", exit_code=result.returncode,
                           input_mode="local_tracks", error_summary=_masked_ffmpeg_lines(result.stderr), **details)
                return False
            merged.replace(self.output_filename)
            diagnostic("dash_export", result="saved", input_mode="local_tracks")
            return True


class KakaoMpdDownloader:
    def __init__(
        self,
        mpd_url: str,
        headers: dict = None,
        cookies: list = None,
        output_filename: str = "output.mp4",
    ):
        self.mpd_url = mpd_url
        self.headers = headers or {}
        self.cookies = cookies or []
        self.output_filename = output_filename

        self.v_dir = "v_t0_mp4_1920_1080_4M_T1"
        self.a_dir = "a_t1_96-44100"

    def _build_req_headers(self):
        cookie_str = "; ".join([f"{c['name']}={c['value']}" for c in self.cookies])
        return {
            "User-Agent": self.headers.get(
                "User-Agent",
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            ),
            "Referer": "https://tv.kakao.com/",
            "Origin": "https://tv.kakao.com",
            "Cookie": cookie_str,
        }

    def _download_track(self, track_name, track_dir, output_path, req_headers, base_url, query_string):
        print(f"  [1/3] {track_name} 다운로드 진행...")
        with output_path.open("wb") as f:
            # init.m4s
            init_url = f"{base_url}{track_dir}/init.m4s{query_string}"
            r_init = requests.get(init_url, headers=req_headers)
            if r_init.status_code != 200:
                diagnostic("track_init", track=track_name, http_status=r_init.status_code)
                print(f"  ❌ {track_name} init 받기 실패 (상태: {r_init.status_code})")
                return False
            f.write(r_init.content)

            # 세그먼트 순차 수집
            idx = 1
            while True:
                seg_name = f"{idx:06d}.m4s"
                seg_url = f"{base_url}{track_dir}/{seg_name}{query_string}"
                r_seg = requests.get(seg_url, headers=req_headers)

                if r_seg.status_code != 200:
                    diagnostic("track_end", track=track_name, segments=idx - 1,
                               http_status=r_seg.status_code)
                    print(f"\n  -> {track_name} 총 {idx - 1}개 조각 수집 완료!")
                    break

                f.write(r_seg.content)
                print(
                    f"\r  -> {track_name} 조각 {seg_name} 수집 중...",
                    end="",
                    flush=True,
                )
                idx += 1
        return True

    def download(self):
        if not self.mpd_url:
            print("❌ MPD 주소가 없어 다운로드를 진행할 수 없습니다.")
            return False

        req_headers = self._build_req_headers()

        base_url = self.mpd_url.split("adaptive.mpd")[0]
        query_string = (
            f"?{self.mpd_url.split('?', 1)[1]}" if "?" in self.mpd_url else ""
        )

        output = Path(self.output_filename)
        with TemporaryDirectory(prefix="daum-tracks-", dir=output.parent) as directory:
            working = Path(directory)
            temp_v = working / "video.m4s"
            temp_a = working / "audio.m4s"
            merged = working / "merged.mp4"
            v_ok = self._download_track(
                "비디오", self.v_dir, temp_v, req_headers, base_url, query_string
            )
            a_ok = self._download_track(
                "오디오", self.a_dir, temp_a, req_headers, base_url, query_string
            )
            if not (v_ok and a_ok):
                return False

            print("\n  [2/3] FFmpeg 합성 진행 중...")
            subprocess.run(
                ["ffmpeg", "-y", "-i", str(temp_v), "-i", str(temp_a),
                 "-c", "copy", str(merged)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            merged.replace(output)
            print("  ✅ [3/3] 변환 성공!\n")
            return True



# ==============================================================================
# 메인 실행 로직
# ==============================================================================
def main(argv=None):
    parser = argparse.ArgumentParser(description="다음 카페 게시글 영상 저장")
    parser.add_argument(
        "url", nargs="?", type=cafe_url,
        help="다음 카페 게시글 URL (생략하면 클립보드의 본문 HTML을 읽습니다)",
    )
    parser.add_argument(
        "--temporary-session", action="store_true",
        help="URL 모드에서 기존 로그인 세션을 쓰지 않고 이번 실행의 세션도 보관하지 않습니다",
    )
    parser.add_argument("--debug-dom", action="store_true",
                        help="카페 본문에서 영상 주변의 안전한 DOM 구조만 로그에 추가합니다")
    args = parser.parse_args(argv)
    if args.temporary_session and not args.url:
        parser.error("--temporary-session에는 게시글 URL이 필요합니다.")
    if args.debug_dom and not args.url:
        parser.error("--debug-dom에는 게시글 URL이 필요합니다.")
    try:
        log_path, stream = open_diagnostic_log()
    except OSError:
        print("로그 폴더를 열 수 없습니다. daum_cafe/logs 쓰기 권한을 확인해 주세요.",
              file=sys.stderr)
        return 1
    print(f"진단 로그: {log_path}", file=sys.stderr)
    with stream:
        token = _DIAGNOSTIC_FILE.set(stream)
        try:
            diagnostic("start", mode="url" if args.url else "clipboard",
                       temporary_session=args.temporary_session)
            result = _run(args)
            diagnostic("finish", exit_code=result)
            return result
        finally:
            _DIAGNOSTIC_FILE.reset(token)


def _run(args):
    if args.url:
        try:
            videos = read_cafe_url(args.url, temporary_session=args.temporary_session,
                                   **({"debug_dom": True} if args.debug_dom else {}))
        except CafeLoginIncomplete:
            print("카카오 로그인이 완료되지 않았습니다. Chrome에서 로그인을 마친 뒤 다시 실행해 주세요.")
            return 1
        except TimeoutException:
            print("지원되는 영상이 확인되지 않았습니다. 진단 로그에서 게시글과 플레이어 상태를 확인해 주세요.")
            return 1
        except (EOFError, KeyboardInterrupt):
            diagnostic("cancelled")
            print("취소했습니다.")
            return 1
        except WebDriverException:
            print("Chrome 연결에 실패했습니다. Chrome 설치와 다른 카페 도구 실행 여부를 확인해 주세요.")
            return 1
        except OSError:
            print("카페 Chrome 프로필을 열 수 없습니다. 홈 디렉터리 권한을 확인해 주세요.")
            return 1
    else:
        print("📋 클립보드에 복사된 HTML을 분석합니다...")
        videos = DaumCafeExtractor().extract_videos_with_titles(pyperclip.paste())
        if not videos:
            print("추출된 동영상이 없습니다. 카페 본문 HTML이 복사됐는지 확인해 주세요.")
            return 1

    try:
        ensure_output_dir(DOWNLOAD_DIR)
    except OSError as exc:
        diagnostic("download_directory", error=type(exc).__name__)
        print("다운로드 폴더를 열 수 없습니다. daum_cafe/downloads 쓰기 권한을 확인해 주세요.")
        return 1
    diagnostic("players_found", count=len(videos))
    print(f"\n총 {len(videos)}개의 동영상을 찾았습니다.")
    # 카페 로그인 쿠키는 읽거나 내보내지 않는다. 기존 재생기용 세션은 별도로 시작한다.
    try:
        finder = MpdUrlFinder()
    except (OSError, WebDriverException, requests.RequestException) as exc:
        diagnostic("player_browser_start", error=type(exc).__name__)
        return 1
    saved = 0
    try:
        for item in videos:
            title = item["title"]
            output_filename = str(DOWNLOAD_DIR / f"{title}.mp4")
            print(f"[{item['index']}/{len(videos)}] 영상 처리 중")
            try:
                mpd_url, headers, cookies = finder.find_mpd_url(item["iframe_url"],
                                                                  **({"debug_dom": True} if args.debug_dom else {}))
            except WebDriverException as exc:
                diagnostic("player_open", index=item["index"], error=type(exc).__name__)
                continue
            if not mpd_url:
                diagnostic("stream_lookup", index=item["index"], result="manifest_not_found")
                print("MPD URL을 찾지 못했습니다. 다음 영상으로 넘어갑니다.")
                continue
            name = urlsplit(mpd_url).path.rsplit("/", 1)[-1].lower()
            if name.endswith(".mpd") and name != "adaptive.mpd":
                body = getattr(finder, "manifest_body", None)
                downloader = StandardDashDownloader(mpd_url, output_filename,
                                                    **({"manifest_body": body} if isinstance(body, bytes) else {}))
            else:
                downloader = KakaoMpdDownloader(mpd_url, headers, cookies, output_filename)
            try:
                ok = downloader.download()
            except (requests.RequestException, OSError, subprocess.SubprocessError) as exc:
                diagnostic("merge" if isinstance(exc, subprocess.CalledProcessError) else "download",
                           index=item["index"], error=type(exc).__name__)
                continue
            if not ok:
                diagnostic("download", index=item["index"], result="track_failed")
            saved += bool(ok)
    finally:
        finder.close()
    diagnostic("save_result", saved=saved, total=len(videos))
    print(f"저장 결과: {saved}/{len(videos)}개")
    return 0 if saved == len(videos) else 1


if __name__ == "__main__":
    raise SystemExit(main())
