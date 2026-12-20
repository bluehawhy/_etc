import argparse
import io
import json
import stat
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from daum_cafe import download_mp4_kakaocafe as app

ARTICLE = "https://cafe.daum.net/sample/board/123"
FRAME = "https://cafe.daum.net/_c21_/bbs_read?datanum=123"
PLAYER = "https://tv.kakao.com/embed/player/cliplink/123"
LOGIN = "https://accounts.kakao.com/login"
SIMPLE_LOGIN = "https://accounts.kakao.com/login/simple/?continue=synthetic"
HTML = ('<div id="user_contents"><p>테스트 영상</p><div class="figure-video">'
        '<iframe src="//tv.kakao.com/embed/player/cliplink/123"></iframe></div></div>')


class ManualCafeLoginTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.log_dir = Path(directory.name) / "logs"
        self.download_dir = Path(directory.name) / "downloads"
        for key, value in (("LOG_DIR", self.log_dir), ("DOWNLOAD_DIR", self.download_dir)):
            override = patch.object(app, key, value)
            override.start()
            self.addCleanup(override.stop)

    def browser(self, html=HTML):
        driver = MagicMock()
        driver.current_window_handle = "post"
        driver.current_url = ARTICLE
        driver.page_source = html
        driver.execute_script.return_value = ARTICLE
        driver.get.side_effect = lambda url: setattr(driver, "current_url", url)
        return driver

    def test_only_https_daum_article_urls(self):
        self.assertEqual(app.cafe_url(ARTICLE), ARTICLE)
        self.assertEqual(app.cafe_url(ARTICLE.replace("cafe.", "m.cafe.")),
                         ARTICLE.replace("cafe.", "m.cafe."))
        for url in ("https://cafe.daum.net/", "https://cafe.daum.net.example/post",
                    "http://cafe.daum.net/post", "https://user@cafe.daum.net/post",
                    "https://cafe.daum.net:444/post"):
            with self.subTest(url=url), self.assertRaises(argparse.ArgumentTypeError):
                app.cafe_url(url)

    def test_login_confirmation_before_lookup_and_return_to_article(self):
        driver = self.browser()
        def open_or_redirect(url):
            driver.current_url = LOGIN if driver.get.call_count == 1 else url

        driver.get.side_effect = open_or_redirect

        def user_signs_in(prompt):
            self.assertIn("직접 로그인", prompt)
            self.assertEqual(driver.get.call_count, 1)
            driver.execute_script.assert_not_called()
            driver.current_url = LOGIN

        videos = app.read_cafe_url(ARTICLE, browser_factory=lambda **_: driver,
                                   confirm=user_signs_in, wait_seconds=0)
        self.assertEqual(videos, [{"index": 1, "title": "테스트 영상", "iframe_url": PLAYER}])
        self.assertEqual([c.args for c in driver.get.call_args_list], [(ARTICLE,), (ARTICLE,)])
        driver.switch_to.window.assert_called_with("post")
        driver.get_cookies.assert_not_called()
        driver.quit.assert_called_once()

    def test_cafe_body_frame_is_supported(self):
        driver = self.browser("")
        frame = MagicMock()
        frame.get_dom_attribute.return_value = "cafe_main"
        frame.get_property.return_value = FRAME
        driver.find_elements.return_value = [frame]
        driver.switch_to.default_content.side_effect = lambda: setattr(driver, "page_source", "")
        driver.switch_to.frame.side_effect = lambda _: setattr(driver, "page_source", HTML)
        driver.execute_script.side_effect = [ARTICLE, FRAME, FRAME]
        self.assertEqual(app._visible_cafe_videos(driver, app.DaumCafeExtractor())[0]["iframe_url"],
                         PLAYER)
        self.assertEqual(driver.page_source, "")

    def test_unrelated_video_and_login_page_not_read(self):
        driver = self.browser(HTML.replace("tv.kakao.com", "unrelated.example"))
        driver.find_elements.return_value = []
        self.assertEqual(app._visible_cafe_videos(driver, app.DaumCafeExtractor()), [])
        driver.execute_script.reset_mock()
        driver.current_url = LOGIN
        self.assertEqual(app._visible_cafe_videos(driver, app.DaumCafeExtractor()), [])
        driver.execute_script.assert_not_called()

    def test_login_window_closes_on_cancel(self):
        driver = self.browser("")
        driver.get.side_effect = lambda _: setattr(driver, "current_url", LOGIN)
        with self.assertRaises(KeyboardInterrupt):
            app.read_cafe_url(ARTICLE, browser_factory=lambda **_: driver,
                              confirm=MagicMock(side_effect=KeyboardInterrupt),
                              wait_seconds=0)
        driver.quit.assert_called_once()

    def test_reused_login_skips_prompt(self):
        driver = self.browser()
        confirm = MagicMock()
        found = app.read_cafe_url(ARTICLE, browser_factory=lambda **_: driver,
                                  confirm=confirm, wait_seconds=0)
        self.assertEqual(found[0]["iframe_url"], PLAYER)
        confirm.assert_not_called()
        driver.get.assert_called_once_with(ARTICLE)
        driver.get_cookies.assert_not_called()
        driver.quit.assert_called_once()

    def test_profile_path_is_stable_and_private(self):
        with TemporaryDirectory() as directory:
            profile = Path(directory) / "cafe"
            with patch.object(app, "CAFE_PROFILE_PATH", profile), \
                 patch.object(app.webdriver, "Chrome") as chrome, \
                 patch.object(app.ChromeDriverManager, "install", return_value="chromedriver"):
                app.new_cafe_browser()
                app.new_cafe_browser()
                for call in chrome.call_args_list:
                    options = call.kwargs["options"]
                    self.assertIn(f"--user-data-dir={profile}", options.arguments)
                    self.assertFalse(options.experimental_options["prefs"]["credentials_enable_service"])
                    self.assertFalse(options.experimental_options["prefs"]["profile.password_manager_enabled"])
                self.assertEqual(profile.stat().st_mode & 0o777, 0o700)

    def test_temporary_session_does_not_touch_profile(self):
        with TemporaryDirectory() as directory:
            profile = Path(directory) / "cafe"
            with patch.object(app, "CAFE_PROFILE_PATH", profile), \
                 patch.object(app.webdriver, "Chrome") as chrome, \
                 patch.object(app.ChromeDriverManager, "install", return_value="chromedriver"):
                app.new_cafe_browser(temporary_session=True)
                self.assertFalse(profile.exists())
                self.assertFalse(any(a.startswith("--user-data-dir=")
                                     for a in chrome.call_args.kwargs["options"].arguments))

    def test_symlink_profile_is_rejected_before_chrome_launch(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.mkdir()
            link = Path(directory) / "cafe"
            link.symlink_to(target, target_is_directory=True)
            with patch.object(app, "CAFE_PROFILE_PATH", link), \
                 patch.object(app.webdriver, "Chrome") as chrome, self.assertRaises(OSError):
                app.new_cafe_browser()
            chrome.assert_not_called()

    def test_cli_passes_temporary_session_flag(self):
        with patch.object(app, "read_cafe_url", side_effect=app.TimeoutException) as read:
            self.assertEqual(app.main(["--temporary-session", ARTICLE]), 1)
            read.assert_called_once_with(ARTICLE, temporary_session=True)

    def test_url_mode_does_not_read_clipboard(self):
        with patch.object(app, "read_cafe_url", side_effect=app.TimeoutException), \
             patch.object(app.pyperclip, "paste") as clipboard, \
             patch.object(app, "MpdUrlFinder") as players:
            self.assertEqual(app.main([ARTICLE]), 1)
        clipboard.assert_not_called()
        players.assert_not_called()

    def test_legacy_clipboard_entry_still_downloads(self):
        with patch.object(app.pyperclip, "paste", return_value=HTML), \
             patch.object(app, "MpdUrlFinder") as players, \
             patch.object(app, "KakaoMpdDownloader") as downloader:
            players.return_value.find_mpd_url.return_value = ("test", {}, [])
            downloader.return_value.download.return_value = True
            self.assertEqual(app.main([]), 0)

    def test_url_mode_passes_only_player_session_to_downloader(self):
        player_cookies = [{"name": "test", "value": "anonymous"}]
        with patch.object(app, "read_cafe_url", return_value=[
            {"index": 1, "title": "테스트 영상", "iframe_url": PLAYER},
        ]), patch.object(app, "MpdUrlFinder") as players, \
             patch.object(app, "KakaoMpdDownloader") as downloader:
            players.return_value.find_mpd_url.return_value = ("test", {"User-Agent": "test"}, player_cookies)
            downloader.return_value.download.return_value = True
            self.assertEqual(app.main([ARTICLE]), 0)
            players.return_value.find_mpd_url.assert_called_once_with(PLAYER)
            downloader.assert_called_once_with("test", {"User-Agent": "test"},
                                               player_cookies, str(self.download_dir / "테스트 영상.mp4"))


    def test_timeout_explains_unsupported_markup_without_private_data(self):
        html = ('<article id="user_contents">PRIVATE_TEXT'
                '<video src="https://example.test/v?token=PRIVATE_TOKEN"></video>'
                '<iframe data-src="https://tv.kakao.com/embed/player/cliplink/123?secret=PRIVATE_TOKEN">'
                '</iframe></article>')
        driver = self.browser(html)
        driver.find_elements.return_value = []
        log = io.StringIO()
        with patch.object(app, "new_cafe_browser", return_value=driver), \
             patch("builtins.input"), redirect_stderr(log):
            with self.assertRaises(app.TimeoutException):
                app.read_cafe_url(ARTICLE, wait_seconds=0)
        lines = [json.loads(line.removeprefix("[진단] ")) for line in log.getvalue().splitlines()]
        self.assertEqual([line["stage"] for line in lines], ["initial_scan"])
        row = lines[-1]["documents"][0]
        self.assertEqual((row["video_tags"], row["lazy_iframes"], row["player_iframes"]), (1, 1, 1))
        self.assertEqual(row["parser_candidates"], 0)
        self.assertNotIn("PRIVATE_", log.getvalue())
        self.assertNotIn("https://", log.getvalue())
        driver.get_cookies.assert_not_called()

    def test_failure_logs_stage_and_not_raw_webdriver_error(self):
        log = io.StringIO()
        factory = MagicMock(side_effect=app.WebDriverException("PRIVATE_TOKEN"))
        with redirect_stderr(log), self.assertRaises(app.WebDriverException):
            app.read_cafe_url(ARTICLE, browser_factory=factory, wait_seconds=0)
        self.assertIn("chrome_start", log.getvalue())
        self.assertIn("WebDriverException", log.getvalue())
        self.assertNotIn("PRIVATE_TOKEN", log.getvalue())

    def test_missing_manifest_marks_stream_lookup(self):
        log = io.StringIO()
        item = {"index": 1, "title": "PRIVATE_TITLE", "iframe_url": PLAYER}
        with patch.object(app, "read_cafe_url", return_value=[item]), \
             patch.object(app, "MpdUrlFinder") as finder, redirect_stderr(log):
            finder.return_value.find_mpd_url.return_value = (None, {}, [])
            self.assertEqual(app.main([ARTICLE]), 1)
        self.assertIn("manifest_not_found", log.getvalue())
        self.assertNotIn("PRIVATE_TITLE", log.getvalue())


    def test_cli_writes_private_timestamped_log_on_read_failure(self):
        driver = self.browser('<article id="user_contents">PRIVATE_TITLE</article>')
        driver.find_elements.return_value = []

        def fast_read(url, **kwargs):
            return read(url, browser_factory=lambda **_: driver, wait_seconds=0,
                        confirm=lambda _: None, **kwargs)

        read = app.read_cafe_url
        with patch.object(app, "read_cafe_url", side_effect=fast_read):
            self.assertEqual(app.main([ARTICLE]), 1)
            self.assertEqual(app.main([ARTICLE]), 1)
        logs = sorted(self.log_dir.glob("*.log"))
        self.assertEqual(len(logs), 2)
        for log in logs:
            self.assertRegex(log.name, r"^download_mp4_kakaocafe_\d{8}_\d{6}_\d{6}\.log$")
            self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
            contents = log.read_text(encoding="utf-8")
            self.assertIn('"stage": "initial_scan"', contents)
            self.assertIn('"exit_code": 1', contents)
            self.assertNotIn(ARTICLE, contents)
            self.assertNotIn("PRIVATE_TITLE", contents)
        driver.get_cookies.assert_not_called()


    def test_cafe_button_opens_popup_and_reuses_single_account(self):
        driver = self.browser("")
        driver.window_handles = ["post"]
        login_button = MagicMock(text="로그인")
        login_button.get_dom_attribute.return_value = None
        account = MagicMock(text="sample@kakao.example")
        account.get_dom_attribute.return_value = None
        add = MagicMock(text="새로운 계정으로 로그인")
        remove = MagicMock(text="×")
        remove.get_dom_attribute.return_value = "sample@kakao.example 계정 삭제"
        heading = MagicMock(text="로그인할 카카오계정 선택")

        def get(url):
            driver.current_url = url
            driver.page_source = HTML if driver.get.call_count > 1 else ""

        def switch(handle):
            driver.current_url = SIMPLE_LOGIN if handle == "popup" else ARTICLE

        def elements(kind, selector):
            if driver.current_url == SIMPLE_LOGIN:
                if selector.startswith("h1"):
                    return [heading]
                return [account, add, remove] if selector.startswith("button") else []
            return [login_button] if selector.startswith("a,") else []

        driver.get.side_effect = get
        driver.switch_to.window.side_effect = switch
        driver.find_elements.side_effect = elements
        login_button.click.side_effect = lambda: driver.window_handles.append("popup")
        account.click.side_effect = lambda: driver.window_handles.remove("popup")
        confirm = MagicMock()
        result = app.read_cafe_url(ARTICLE, browser_factory=lambda **_: driver,
                                   confirm=confirm, wait_seconds=0)
        self.assertEqual(result[0]["iframe_url"], PLAYER)
        login_button.click.assert_called_once()
        account.click.assert_called_once()
        add.click.assert_not_called()
        remove.click.assert_not_called()
        confirm.assert_not_called()
        driver.get_cookies.assert_not_called()

    def test_multiple_accounts_require_manual_choice(self):
        driver = self.browser()
        driver.current_url = SIMPLE_LOGIN
        first = MagicMock(text="first@kakao.example")
        second = MagicMock(text="second@kakao.example")
        first.get_dom_attribute.return_value = None
        second.get_dom_attribute.return_value = None
        heading = MagicMock(text="계정 선택")
        driver.find_elements.side_effect = lambda _, selector: (
            [heading] if selector.startswith("h1") else
            [first, second] if selector.startswith("button") else []
        )
        self.assertIsNone(app._single_kakao_account(driver))
        first.click.assert_not_called()
        second.click.assert_not_called()

    def test_auth_form_and_other_sites_do_not_select_any_account(self):
        driver = self.browser()
        driver.current_url = SIMPLE_LOGIN
        driver.find_elements.return_value = [MagicMock()]
        self.assertIsNone(app._single_kakao_account(driver))
        driver.current_url = "https://accounts.kakao.com.example/login"
        driver.find_elements.reset_mock()
        self.assertIsNone(app._single_kakao_account(driver))
        driver.find_elements.assert_not_called()

    def test_article_with_missing_video_does_not_click_login(self):
        driver = self.browser('<div id="user_contents">본문은 있습니다</div>')
        confirm = MagicMock()
        with patch.object(app, "_cafe_login_button") as login, self.assertRaises(app.TimeoutException):
            app.read_cafe_url(ARTICLE, browser_factory=lambda **_: driver,
                              confirm=confirm, wait_seconds=0)
        login.assert_not_called()
        confirm.assert_not_called()


    def test_login_button_does_not_follow_an_unrelated_host(self):
        driver = self.browser("")
        button = MagicMock(text="로그인")
        button.get_dom_attribute.return_value = "https://unrelated.example/login"
        driver.find_elements.side_effect = lambda _, selector: (
            [button] if selector.startswith("a,") else []
        )
        self.assertFalse(app._cafe_login_button(driver, click=True))
        button.click.assert_not_called()


    def test_debug_dom_is_opt_in_and_does_not_log_private_attribute_values(self):
        html = ('<section id="user_contents"><div class="figure-video PRIVATE_CLASS">'
                '<iframe src="https://tv.kakao.com/embed/player/cliplink/123?token=PRIVATE_TOKEN" '
                'data-video-url="PRIVATE_URL" title="PRIVATE_ACCOUNT" '
                'srcdoc="PRIVATE_SRCDOC" data-PRIVATE_ATTR="PRIVATE_VALUE"></iframe>'
                '<script>let account = "PRIVATE_JS";</script>'
                '<p>PRIVATE_POST</p></div></section>')
        for debug in (False, True):
            with self.subTest(debug=debug):
                driver = self.browser(html)
                snapshot = {}
                found = app._visible_cafe_videos(driver, app.DaumCafeExtractor(), snapshot,
                                                  debug_dom=debug)
                self.assertEqual(len(found), 1)
                row = snapshot["documents"][0]
                self.assertEqual("dom_structure" in row, debug)
                if debug:
                    figure, iframe = row["dom_structure"]["nodes"]
                    self.assertEqual(figure["classes"], ["figure-video"])
                    self.assertEqual(figure["other_class_count"], 1)
                    self.assertEqual(iframe["source_kind"], "kakao_player")
                    self.assertEqual(iframe["attributes_present"], ["data-video-url", "src", "srcdoc"])
                    self.assertEqual(iframe["ancestors"][1]["marker"], "user_contents")
                self.assertNotIn("PRIVATE_", json.dumps(snapshot))

    def test_debug_dom_reaches_url_mode_and_fails_without_url(self):
        with patch.object(app, "read_cafe_url", side_effect=app.TimeoutException) as scan:
            self.assertEqual(app.main(["--debug-dom", ARTICLE]), 1)
            scan.assert_called_once_with(ARTICLE, temporary_session=False, debug_dom=True)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            app.main(["--debug-dom"])

    def test_debug_dom_is_saved_in_failure_log_only_when_enabled(self):
        html = ('<div id="user_contents"><video src="blob:PRIVATE_TOKEN"></video>'
                '<a href="https://example.test/PRIVATE_PATH">PRIVATE_ACCOUNT</a></div>')
        original = app.read_cafe_url
        def fast_read(url, **kwargs):
            return original(url, browser_factory=lambda **_: self.browser(html),
                            wait_seconds=0, **kwargs)

        with patch.object(app, "read_cafe_url", side_effect=fast_read):
            self.assertEqual(app.main([ARTICLE]), 1)
            self.assertEqual(app.main(["--debug-dom", ARTICLE]), 1)
        base, debug = sorted(self.log_dir.glob("*.log"))
        self.assertNotIn("dom_structure", base.read_text(encoding="utf-8"))
        detailed = debug.read_text(encoding="utf-8")
        self.assertIn('"dom_structure"', detailed)
        self.assertIn('"source_kind": "inline"', detailed)
        self.assertNotIn("PRIVATE_", detailed)


    def test_unnamed_cafe_iframe_is_checked_and_recognizes_player(self):
        driver = self.browser('<iframe src="' + FRAME + '"></iframe>')
        frame = MagicMock()
        frame.get_dom_attribute.return_value = None
        frame.get_property.return_value = FRAME
        driver.find_elements.return_value = [frame]
        driver.switch_to.frame.side_effect = lambda _: setattr(driver, "page_source", HTML)
        driver.execute_script.side_effect = [ARTICLE, FRAME, FRAME]
        snapshot = {}
        video = app._visible_cafe_videos(driver, app.DaumCafeExtractor(), snapshot)
        self.assertEqual(video[0]["iframe_url"], PLAYER)
        self.assertEqual(snapshot["body_frames"], 0)
        self.assertEqual(snapshot["cafe_frames"], 1)
        self.assertEqual(snapshot["documents"][1]["location"], "top/iframe[1]")

    def test_cafe_frame_redirect_outside_cafe_is_not_read(self):
        driver = self.browser('<iframe src="' + FRAME + '"></iframe>')
        frame = MagicMock()
        frame.get_dom_attribute.return_value = None
        frame.get_property.return_value = FRAME
        driver.find_elements.return_value = [frame]
        driver.switch_to.frame.side_effect = lambda _: setattr(driver, "page_source", HTML)
        driver.execute_script.side_effect = [ARTICLE, LOGIN]
        snapshot = {}
        self.assertEqual(app._visible_cafe_videos(driver, app.DaumCafeExtractor(), snapshot), [])
        self.assertEqual(snapshot["skipped_frames"], 1)
        self.assertEqual(len(snapshot["documents"]), 1)


    def test_debug_distinguishes_template_iframe_from_live_iframe(self):
        html = ('<template><iframe src="' + FRAME + '"></iframe></template>'
                '<iframe src="https://third.example/PRIVATE_TOKEN"></iframe>')
        driver = self.browser(html)
        actual = MagicMock()
        actual.get_dom_attribute.return_value = None
        actual.get_property.return_value = "https://third.example/PRIVATE_TOKEN"
        driver.find_elements.return_value = [actual]
        snapshot = {}
        self.assertEqual(app._visible_cafe_videos(driver, app.DaumCafeExtractor(), snapshot,
                                                  debug_dom=True), [])
        document = snapshot["documents"][0]
        self.assertEqual(document["iframes"], 2)
        self.assertEqual(document["live_iframes"], 1)
        self.assertEqual(document["dom_structure"]["nodes"][0]["inert_container"], "template")
        self.assertEqual(document["frame_checks"][0]["result"], "source_not_cafe")
        self.assertNotIn("PRIVATE_TOKEN", json.dumps(snapshot))
        driver.switch_to.frame.assert_not_called()

    def test_frame_uses_declared_cafe_src_if_browser_property_is_empty(self):
        driver = self.browser('<iframe src="/_c21_/bbs_read?datanum=123"></iframe>')
        frame = MagicMock()
        frame.get_dom_attribute.side_effect = lambda key: "/_c21_/bbs_read?datanum=123" if key == "src" else None
        frame.get_property.return_value = ""
        driver.find_elements.return_value = [frame]
        driver.switch_to.frame.side_effect = lambda _: setattr(driver, "page_source", HTML)
        driver.execute_script.side_effect = [ARTICLE, FRAME, FRAME]
        snapshot = {}
        found = app._visible_cafe_videos(driver, app.DaumCafeExtractor(), snapshot, debug_dom=True)
        self.assertEqual(found[0]["iframe_url"], PLAYER)
        self.assertEqual(snapshot["documents"][0]["frame_checks"][0]["result"], "scanned")


    def test_regular_login_path_never_selects_saved_account(self):
        driver = self.browser()
        driver.current_url = LOGIN
        self.assertIsNone(app._single_kakao_account(driver))
        driver.find_elements.assert_not_called()


    def test_masked_html_keeps_controls_and_masks_auth_values_before_logging(self):
        raw = ('<form action="https://accounts.kakao.com/PRIVATE_CALLBACK">'
               '<h2 class="tit_g PRIVATE_CLASS">로그인할 카카오계정 선택</h2>'
               '<button class="btn_account">user@private.example</button>'
               '<input type="hidden" value="PRIVATE_TOKEN">'
               '<script>const secret="PRIVATE_JS";</script></form>')
        browser = self.browser(raw)
        browser.current_url = SIMPLE_LOGIN
        out = io.StringIO()
        with redirect_stderr(out):
            app._debug_auth_html(browser, "before_account_click", True)
        log = out.getvalue()
        self.assertIn("before_account_click", log)
        self.assertIn("로그인할 카카오계정 선택", log)
        self.assertIn("계정 정보 숨김", log)
        self.assertIn("btn_account", log)
        self.assertNotIn("private.example", log)
        self.assertNotIn("PRIVATE_", log)
        browser.get_cookies.assert_not_called()

    def test_html_snapshot_skips_unrelated_domains_and_is_opt_in(self):
        browser = self.browser("<button>PRIVATE_TEXT</button>")
        browser.current_url = "https://accounts.kakao.com.example/login/simple/"
        log = io.StringIO()
        with redirect_stderr(log):
            app._debug_auth_html(browser, "outside", True)
            browser.current_url = SIMPLE_LOGIN
            app._debug_auth_html(browser, "disabled", False)
        self.assertEqual(log.getvalue(), "")


    def test_cafe_login_button_inside_unnamed_cafe_iframe(self):
        driver = self.browser()
        frame = MagicMock()
        frame.get_property.return_value = FRAME
        button = MagicMock(text="로그인")
        button.get_dom_attribute.return_value = "javascript:;"
        state = {"inside": False}
        driver.switch_to.default_content.side_effect = lambda: state.update(inside=False)
        driver.switch_to.parent_frame.side_effect = lambda: state.update(inside=False)
        driver.switch_to.frame.side_effect = lambda _: state.update(inside=True)
        driver.execute_script.return_value = FRAME

        def elements(_, selector):
            if selector == "iframe":
                return [] if state["inside"] else [frame]
            return [button] if state["inside"] else []

        driver.find_elements.side_effect = elements
        self.assertTrue(app._cafe_login_button(driver))
        button.click.assert_not_called()
        self.assertTrue(app._cafe_login_button(driver, click=True))
        button.click.assert_called_once()
        self.assertFalse(state["inside"])

    def test_cafe_login_ignores_iframe_that_redirects_to_other_host(self):
        driver = self.browser()
        frame = MagicMock()
        frame.get_property.return_value = FRAME
        driver.find_elements.side_effect = lambda _, selector: [frame] if selector == "iframe" else []
        driver.execute_script.return_value = "https://unrelated.example/"
        self.assertFalse(app._cafe_login_button(driver, click=True))
        self.assertEqual(driver.find_elements.call_count, 2)


    def test_video_address_diagnostics_reveal_only_public_host_and_format(self):
        raw = ('<div class="figure-video" data-video-url="//secret-subdomain.daumcdn.net/private-id.m3u8?token=secret">'
               '<iframe src="http://kakaotv.daum.net/embed/player/cliplink/private-id?token=secret#private"></iframe>'
               '</div>')
        rows = app._video_address_diagnostics(app.BeautifulSoup(raw, "html.parser"), ARTICLE)
        self.assertEqual(rows[0]["iframe_src"], {
            "scheme": "http", "family": "daum.net", "host": "kakaotv.daum.net",
            "route_kind": "embedded_player", "accepted": False,
        })
        self.assertEqual(rows[0]["data_video_url"]["route_kind"], "hls")
        self.assertIsNone(rows[0]["data_video_url"]["host"])
        self.assertNotIn("private-id", json.dumps(rows))
        self.assertNotIn("secret", json.dumps(rows))


    def test_four_daum_embeds_from_signed_in_article_pass_player_filter(self):
        cafe_player = "https://kakaotv.daum.net/embed/player/cliplink/"
        sources = [cafe_player + f"fixture-{i}" for i in range(4)]
        html = '<div id="user_contents">' + "".join(
            '<div class="figure-video" data-video-url="' + url + '">'
            '<iframe src="' + url + '"></iframe></div>' for url in sources
        ) + '</div>'
        driver = self.browser(html)
        snapshot = {}
        found = app._visible_cafe_videos(driver, app.DaumCafeExtractor(), snapshot, debug_dom=True)
        self.assertEqual([item["iframe_url"] for item in found], sources)
        self.assertEqual(snapshot["documents"][0]["accepted_players"], 4)
        self.assertTrue(all(row["iframe_src"]["accepted"]
                            for row in snapshot["documents"][0]["video_addresses"]))

    def test_daum_player_does_not_allow_unrelated_urls(self):
        for address in ("http://kakaotv.daum.net/embed/player/cliplink/example",
                        "https://kakaotv.daum.net/login",
                        "https://kakaotv.daum.net.other.example/embed/player/cliplink/example",
                        "https://user@kakaotv.daum.net/embed/player/cliplink/example"):
            with self.subTest(address=address):
                self.assertFalse(app.player_url_allowed(address))


    def test_player_clicks_visible_play_then_detects_successful_manifest(self):
        driver = self.browser()
        driver.current_url = PLAYER
        driver.get.side_effect = None
        button = MagicMock(text="재생", tag_name="button")
        button.get_dom_attribute.return_value = None
        driver.find_elements.return_value = [button]
        driver.execute_script.side_effect = [False, "agent"]
        url = "https://media.example/fixture.mpd?token=PRIVATE"
        event = {"message": json.dumps({"message": {"method": "Network.responseReceived",
                 "params": {"requestId": "media", "response": {"url": url, "status": 200}}}})}
        driver.execute_cdp_cmd.return_value = {"body": "<MPD><Period/></MPD>"}
        driver.get_log.side_effect = [[], [], [event]]
        finder = app.MpdUrlFinder.__new__(app.MpdUrlFinder)
        finder.driver = driver
        log = io.StringIO()
        with redirect_stderr(log):
            result, headers, _ = finder.find_mpd_url(PLAYER, wait_seconds=0)
        self.assertEqual(result, url)
        self.assertEqual(headers, {})
        driver.get_cookies.assert_not_called()
        self.assertEqual([call.args[0] for call in driver.get.call_args_list], ["about:blank", PLAYER])
        button.click.assert_called_once()
        self.assertIn('"result": "clicked"', log.getvalue())
        self.assertNotIn("PRIVATE", log.getvalue())

    def test_player_does_not_click_when_manifest_access_is_denied(self):
        driver = self.browser()
        driver.current_url = PLAYER
        driver.get.side_effect = None
        event = {"message": json.dumps({"message": {"method": "Network.responseReceived",
                 "params": {"response": {"url": "https://media.example/adaptive.mpd", "status": 403}}}})}
        driver.get_log.side_effect = [[], [event]]
        finder = app.MpdUrlFinder.__new__(app.MpdUrlFinder)
        finder.driver = driver
        log = io.StringIO()
        with redirect_stderr(log):
            self.assertEqual(finder.find_mpd_url(PLAYER, wait_seconds=0), (None, {}, []))
        driver.find_elements.assert_not_called()
        driver.get_cookies.assert_not_called()
        self.assertIn('"result": "access_denied"', log.getvalue())


    def test_protected_and_live_dash_are_not_eligible_for_export(self):
        examples = [
            (b'<MPD><Period><AdaptationSet><ContentProtection/></AdaptationSet></Period></MPD>',
             "protected_stream"),
            (b'<MPD type="dynamic"/>', "live_manifest"),
            (b'<!DOCTYPE MPD [<!ENTITY token "SECRET">]><MPD/>', "invalid_manifest"),
        ]
        for body, kind in examples:
            with self.subTest(kind=kind):
                self.assertEqual(app._dash_manifest_kind(body), kind)

    def test_standard_dash_is_saved_atomically_without_auth_headers(self):
        self.download_dir.mkdir()
        output = self.download_dir / "output.mp4"
        url = "https://media.example/example.mpd"
        def run(argv, **kwargs):
            self.assertEqual(argv[argv.index("-i") + 1], url)
            self.assertNotIn("-cookies", argv)
            self.assertNotIn("-headers", argv)
            self.assertFalse(output.exists())
            Path(argv[-1]).write_bytes(b"test mp4")
            return MagicMock(returncode=0)
        with patch.object(app.subprocess, "run", side_effect=run):
            self.assertTrue(app.StandardDashDownloader(url, output).download())
        self.assertEqual(output.read_bytes(), b"test mp4")


    def test_cli_uses_standard_dash_export_for_nonlegacy_manifest(self):
        row = {"index": 1, "title": "fixture", "iframe_url": PLAYER}
        url = "https://media.example/fixture.mpd"
        with patch.object(app, "read_cafe_url", return_value=[row]), \
             patch.object(app, "MpdUrlFinder") as finder, \
             patch.object(app, "StandardDashDownloader") as standard, \
             patch.object(app, "KakaoMpdDownloader") as legacy:
            finder.return_value.find_mpd_url.return_value = (url, {}, [])
            standard.return_value.download.return_value = True
            self.assertEqual(app.main([ARTICLE]), 0)
        standard.assert_called_once_with(url, str(self.download_dir / "fixture.mp4"))
        legacy.assert_not_called()


    def test_output_directories_are_next_to_tool_not_the_current_directory(self):
        self.assertEqual(app.TOOL_DIR.name, "daum_cafe")
        logs = self.log_dir
        with patch.object(app, "read_cafe_url", side_effect=app.TimeoutException):
            self.assertEqual(app.main([ARTICLE]), 1)
        self.assertEqual(len(list(logs.glob("*.log"))), 1)
        self.assertFalse(self.download_dir.exists())

    def test_legacy_intermediates_are_cleaned_inside_download_directory(self):
        self.download_dir.mkdir()
        dest = self.download_dir / "legacy.mp4"
        downloader = app.KakaoMpdDownloader("https://media.example/adaptive.mpd", output_filename=dest)
        def track(_, __, path, *args):
            self.assertEqual(path.parent.parent, self.download_dir)
            path.write_bytes(b"track")
            return True
        def mux(argv, **kwargs):
            Path(argv[-1]).write_bytes(b"movie")
        with patch.object(downloader, "_download_track", side_effect=track), \
             patch.object(app.subprocess, "run", side_effect=mux):
            self.assertTrue(downloader.download())
        self.assertEqual(list(self.download_dir.iterdir()), [dest])


    def test_ffmpeg_http_error_status_is_logged_without_private_address(self):
        self.download_dir.mkdir()
        dest = self.download_dir / "blocked.mp4"
        stderr = b"[https] HTTP error 403 Forbidden for https://example.test/path?token=PRIVATE"
        log = io.StringIO()
        with patch.object(app.subprocess, "run", return_value=MagicMock(returncode=8, stderr=stderr)) as run, \
             redirect_stderr(log):
            self.assertFalse(app.StandardDashDownloader("https://example.test/manifest.mpd", dest).download())
        run.assert_called_once()  # HTTP 403은 요청 방식을 바꿔 재시도하지 않는다.
        args = run.call_args.args[0]
        self.assertEqual(args[args.index("-loglevel") + 1], "warning")
        self.assertIn('"reason": "access_denied"', log.getvalue())
        self.assertIn('"http_statuses": [403]', log.getvalue())
        self.assertNotIn("PRIVATE", log.getvalue())
        self.assertFalse(dest.exists())
        self.assertEqual(list(self.download_dir.iterdir()), [])

    def test_ffmpeg_error_classifier_reports_status_or_protocol_not_raw_message(self):
        self.assertEqual(app._ffmpeg_failure(b"Server returned 4XX Client Error, but not one of 40{0,1,3,4}"),
                         {"reason": "http_error", "http_statuses": []})
        self.assertEqual(app._ffmpeg_failure(b"Server returned 404 Not Found"),
                         {"reason": "http_error", "http_statuses": [404]})
        self.assertEqual(app._ffmpeg_failure(b"Protocol file not on whitelist"),
                         {"reason": "protocol_unavailable", "http_statuses": []})


    def test_http_416_retries_once_with_sequential_manifest_request(self):
        self.download_dir.mkdir()
        dest = self.download_dir / "retry.mp4"
        calls = []
        def run(argv, **kwargs):
            calls.append(argv)
            tmp = Path(argv[-1])
            if len(calls) == 1:
                tmp.write_bytes(b"incomplete")
                return MagicMock(returncode=8, stderr=b"HTTP error 416 Requested Range Not Satisfiable")
            self.assertFalse(tmp.exists())
            tmp.write_bytes(b"complete")
            return MagicMock(returncode=0)

        with patch.object(app.subprocess, "run", side_effect=run):
            self.assertTrue(app.StandardDashDownloader("https://example.test/fixture.mpd", dest).download())
        self.assertEqual(len(calls), 2)
        self.assertNotIn("-seekable", calls[0])
        self.assertEqual(calls[1][calls[1].index("-seekable") + 1], "0")
        self.assertEqual(dest.read_bytes(), b"complete")

    def test_second_http_416_does_not_retry_again(self):
        self.download_dir.mkdir()
        dest = self.download_dir / "failed.mp4"
        failure = MagicMock(returncode=8, stderr=b"HTTP error 416 Requested Range Not Satisfiable")
        with patch.object(app.subprocess, "run", return_value=failure) as run:
            self.assertFalse(app.StandardDashDownloader("https://example.test/fixture.mpd", dest).download())
        self.assertEqual(run.call_count, 2)
        self.assertFalse(dest.exists())


    def test_416_reuses_checked_browser_manifest_without_new_manifest_request(self):
        self.download_dir.mkdir()
        dest = self.download_dir / "browser.mp4"
        body = b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period/></MPD>'
        calls = []
        def run(argv, **kwargs):
            calls.append(argv)
            if len(calls) == 1:
                self.assertIsNone(kwargs["input"])
                return MagicMock(returncode=8, stderr=b"HTTP error 416 Requested Range Not Satisfiable")
            self.assertIn("pipe:0", argv)
            self.assertIn(b"https://media.example/videos/", kwargs["input"])
            self.assertNotIn(b"PRIVATE_TOKEN", kwargs["input"])
            Path(argv[-1]).write_bytes(b"movie")
            return MagicMock(returncode=0)

        with patch.object(app.subprocess, "run", side_effect=run):
            self.assertTrue(app.StandardDashDownloader(
                "https://media.example/videos/main.mpd?token=PRIVATE_TOKEN", dest, manifest_body=body,
            ).download())
        self.assertEqual(len(calls), 2)
        self.assertEqual(dest.read_bytes(), b"movie")

    def test_protected_manifest_cannot_be_reused_by_pipe(self):
        body = b'<MPD><Period><ContentProtection/></Period></MPD>'
        self.assertIsNone(app._manifest_for_pipe(body, "https://media.example/main.mpd"))


    def test_failed_browser_manifest_reports_structure_and_masked_ffmpeg_error(self):
        self.download_dir.mkdir()
        body = b'<MPD><Period id="PRIVATE"><SegmentBase indexRange="1-2"/><Representation/></Period></MPD>'
        replies = [
            MagicMock(returncode=8, stderr=b"HTTP error 416"),
            MagicMock(returncode=234, stderr=(
                b"[dash @ 0xcafe] Failed to open an initialization section: https://secret.test/?token=PRIVATE\n"
                b"Error opening input: Invalid argument for 'private@example.test'"
            )),
        ]
        log = io.StringIO()
        with patch.object(app.subprocess, "run", side_effect=replies), redirect_stderr(log):
            self.assertFalse(app.StandardDashDownloader(
                "https://example.test/source.mpd", self.download_dir / "failed.mp4", manifest_body=body,
            ).download())
        row = json.loads(log.getvalue().splitlines()[-1].removeprefix("[진단] "))
        self.assertEqual(row["input_mode"], "browser_manifest")
        self.assertEqual(row["manifest_shape"]["SegmentBase"], 1)
        self.assertEqual(row["manifest_shape"]["byte_range_elements"], 1)
        self.assertIn("failed to open an initialization section", row["error_summary"][0])
        for secret in ("PRIVATE", "secret.test", "private@example.test", "0xcafe"):
            self.assertNotIn(secret, log.getvalue())


if __name__ == "__main__":
    unittest.main()
