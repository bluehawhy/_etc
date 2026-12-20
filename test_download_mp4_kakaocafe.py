import argparse
import unittest
from unittest.mock import MagicMock, patch

import download_mp4_kakaocafe as app

ARTICLE = "https://cafe.daum.net/sample/board/123"
FRAME = "https://cafe.daum.net/_c21_/bbs_read?datanum=123"
PLAYER = "https://tv.kakao.com/embed/player/cliplink/123"
LOGIN = "https://accounts.kakao.com/login"
HTML = ('<div id="user_contents"><p>테스트 영상</p><div class="figure-video">'
        '<iframe src="//tv.kakao.com/embed/player/cliplink/123"></iframe></div></div>')


class ManualCafeLoginTests(unittest.TestCase):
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

        def user_signs_in(prompt):
            self.assertIn("직접 로그인", prompt)
            self.assertEqual(driver.get.call_count, 1)
            driver.execute_script.assert_not_called()
            driver.current_url = LOGIN

        videos = app.read_cafe_url(ARTICLE, browser_factory=lambda: driver,
                                   confirm=user_signs_in, wait_seconds=0)
        self.assertEqual(videos, [{"index": 1, "title": "테스트 영상", "iframe_url": PLAYER}])
        self.assertEqual([c.args for c in driver.get.call_args_list], [(ARTICLE,), (ARTICLE,)])
        driver.switch_to.window.assert_called_once_with("post")
        driver.get_cookies.assert_not_called()
        driver.quit.assert_called_once()

    def test_cafe_body_frame_is_supported(self):
        driver = self.browser("")
        driver.find_elements.return_value = ["body frame"]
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
        driver = self.browser()
        with self.assertRaises(KeyboardInterrupt):
            app.read_cafe_url(ARTICLE, browser_factory=lambda: driver,
                              confirm=MagicMock(side_effect=KeyboardInterrupt))
        driver.quit.assert_called_once()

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
                                               player_cookies, "테스트 영상.mp4")


if __name__ == "__main__":
    unittest.main()
