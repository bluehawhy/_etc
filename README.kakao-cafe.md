# 다음 카페 동영상 저장

Python 3, 데스크톱 Chrome, FFmpeg가 필요합니다. macOS에서 처음 설정할 때:

```bash
brew install ffmpeg
python3 -m venv .venv
source .venv/bin/activate
python -m pip install requests pyperclip beautifulsoup4 selenium webdriver-manager
```

## 게시글 URL로 실행

```bash
source .venv/bin/activate
python download_mp4_kakaocafe.py 'https://cafe.daum.net/카페/게시판/글번호'
```

1. 따로 열린 Chrome에서 로그인 안내가 나오면 직접 카카오 계정으로 로그인합니다. 공개 글이면 건너뜁니다.
2. 게시글을 볼 수 있게 되면 터미널로 돌아와 **Enter**를 누릅니다. 로그인 뒤 다른 페이지로 이동했다면 스크립트가 같은 세션에서 처음 지정한 글을 다시 엽니다.
3. 지원되는 카카오 재생기의 영상은 실행한 폴더에 `영상 제목.mp4`로 저장됩니다.

카페 로그인 창에는 기본 Chrome 프로필을 사용하지 않으며, 스크립트는 로그인 정보나 카페 쿠키를 읽거나 내려받기 요청으로 넘기지 않습니다. 게시글 확인이 끝나면 로그인용 Chrome을 닫고, 영상 확인은 기존 별도 재생 세션을 사용합니다. 카페 로그인 세션에서만 재생되는 영상, 지원되지 않는 재생기, 접근 또는 복사가 제한된 영상은 저장되지 않을 수 있습니다. 다운로드 권한이 있는 영상에만 사용하세요.

URL을 생략하면 기존처럼 클립보드에 복사해 둔 게시글 본문 HTML을 읽습니다.

```bash
python -m unittest test_download_mp4_kakaocafe
```
