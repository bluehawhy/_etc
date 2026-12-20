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
python daum_cafe/download_mp4_kakaocafe.py 'https://cafe.daum.net/카페/게시판/글번호'
```

1. 세션이 유효하거나 공개 글이면 Chrome이 바로 게시글을 읽습니다.
2. 로그인이 필요한 화면에서 확인된 **로그인** 버튼을 눌러 로그인 창을 엽니다. 버튼이 이름 없는 다음 카페 프레임 안에 있어도 탐색하며, 외부 사이트로 이동한 프레임에서는 클릭하지 않습니다. 카카오 간편로그인의 ‘로그인할 카카오계정 선택’ 화면에서 저장된 계정이 하나만 확인되면 해당 행만 선택합니다. 새 계정 로그인, 계정 삭제, 동의 버튼은 누르지 않습니다. 여러 계정, 비밀번호, 추가 인증이 필요하면 Chrome에서 직접 마친 다음 **Enter**를 누르세요. 로그인 뒤에는 처음 지정한 글로 돌아옵니다. 글이 열렸지만 영상 인식이 실패한 경우에는 로그인 요청을 띄우지 않습니다.
3. 지원되는 카카오 재생기의 영상은 저장소의 `daum_cafe/downloads/`에 `영상 제목.mp4`로 저장됩니다.

로그인 세션은 기본 Chrome과 분리된 로컬 프로필 `~/.daum-cafe-video-chrome`에 Chrome이 보관합니다. 스크립트는 비밀번호를 저장하지 않고 카페 쿠키를 읽거나 다운로드 요청에 넘기지 않습니다. 사이트에서 세션을 만료시키면 다시 직접 로그인합니다. 이 폴더를 공유하거나 저장소에 올리지 마세요. 공용 컴퓨터에서는 다음과 같이 임시 세션을 사용하세요.

```bash
python daum_cafe/download_mp4_kakaocafe.py --temporary-session '게시글 URL'
```

영상 확인은 기존 별도 재생 세션을 사용합니다. 카페 로그인 세션에서만 재생되는 영상, 지원되지 않는 재생기, 접근 또는 복사가 제한된 영상은 저장되지 않을 수 있습니다. 다운로드 권한이 있는 영상에만 사용하세요.

URL을 생략하면 기존처럼 클립보드에 복사해 둔 게시글 본문 HTML을 읽습니다.

```bash
python -m unittest daum_cafe.test_download_mp4_kakaocafe
```

## 실패 로그

저장소의 `daum_cafe/logs/`에 `download_mp4_kakaocafe_YYYYMMDD_HHMMSS_마이크로초.log`가 실행마다 생성됩니다. `[진단]` 줄에는 로그인 페이지 여부, 본문·프레임·영상 요소 개수, 플레이어 탐색 및 저장 단계가 기록됩니다. `initial_scan`은 첫 게시글 검사, `login_window`와 `account_selection`은 로그인 창과 계정 선택, `confirmed_scan`은 로그인 후 재검사입니다. 쿠키, 계정 정보, 게시글 본문, 영상 URL은 기록하지 않으며 `*.log`는 Git에서 제외됩니다.

### 영상 구조를 더 자세히 확인하기

```bash
python daum_cafe/download_mp4_kakaocafe.py --debug-dom '게시글 URL'
```

영상·iframe 후보 최대 20개에 대해 태그, 알려진 플레이어 클래스·본문 식별자, 상위 태그, 속성의 존재 여부와 주소 유형만 기록합니다. 그 외 클래스는 개수만 기록합니다. 카페 게시글·본문 프레임, 로그인 창, 계정 클릭 직전, 수동 로그인 안내, 로그인 후 재검사, 재생기 확인에는 실제 태그 계층을 재구성한 `masked_html`도 기록합니다. 알려진 UI 문구·선택자만 남기며, HTML·자바스크립트 원문, 계정 주소, 속성의 비밀값 및 게시글 내용을 파일에 쓰지 않습니다.

본문 iframe에 이름이 없어도 다음 카페 주소이고 이동 후에도 다음 카페인 경우에만 제한된 깊이로 검사합니다. 로그의 `cafe_frames`는 실제로 검사한 카페 프레임 수입니다.

중첩 프레임 문제가 있으면 `--debug-dom` 로그의 `live_iframes`를 HTML의 `iframes` 수와 비교하세요. `frame_checks`에는 외부 주소, 이동 중, 프레임 교체, 검사 완료 등 실제 처리 결과가 주소 원문 없이 기록됩니다.

`video_addresses`에는 후보별 iframe과 게시글 속성의 주소 형식, 제작사 도메인 범주, 알려진 공개 호스트 이름과 기존 허용 여부만 나옵니다. 전체 주소나 영상 ID는 남기지 않습니다.

다음 카페의 `https://kakaotv.daum.net/embed/…` 삽입형 재생기도 인식합니다. 재생기 인식과 영상 저장 성공 여부는 별도이며, 사이트가 제공하지 않는 접근 권한을 우회하지 않습니다.

재생기가 자동으로 재생하지 않으면 공식 재생기의 표시된 재생 버튼을 한 번 누르고 미디어 응답을 기다립니다. 로그에는 요청 주소 대신 감지된 형식과 응답 상태만 남깁니다. 접근 거부 응답은 우회하지 않습니다.

파일명이 `adaptive.mpd`가 아닌 표준 DASH도 처리합니다. 브라우저가 받은 MPD가 비보호 정적 영상일 때만 FFmpeg 저장을 시도합니다. 보호된 영상이나 라이브 스트림은 저장하지 않으며 FFmpeg에 로그인 쿠키를 넘기지 않습니다.

위 명령은 저장소 최상위에서 실행합니다. 기존 `python download_mp4_kakaocafe.py` 명령도 계속 동작하며 저장 위치는 같습니다. 로그·다운로드 폴더는 필요할 때 자동 생성되며 Git에 포함되지 않습니다. 기존에 루트에 저장한 파일은 자동으로 옮기지 않습니다.

FFmpeg 저장 실패 시 `dash_export`에 `reason`과 확인된 HTTP 상태만 기록합니다. FFmpeg 오류 원문, 서명된 URL 및 토큰은 로그 파일에 기록하지 않습니다.
FFmpeg가 HTTP 상태를 경고 수준으로 출력하는 경우도 읽지만, 원문은 저장하거나 표시하지 않습니다.

저장 요청에서 HTTP 416만 발생하면 MPD 파일을 구간 요청 없이 순차 읽기 방식으로 한 번 다시 열어 봅니다. 401·403 등 다른 오류에는 이 재시도를 하지 않습니다.

브라우저가 정상적으로 수신한 비보호 목록은 저장 시 HTTP 416이 나면 메모리에서 FFmpeg에 전달합니다. 원본 주소는 상대 경로 해석에만 사용하며, 목록 원문과 인증 정보를 파일이나 로그에 쓰지 않습니다.
