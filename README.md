# 개인 도구 모음

| 폴더 | 도구 | 기본 결과 위치 |
|---|---|---|
| [daum_cafe/](daum_cafe/README.md) | 다음 카페 영상 저장 | `daum_cafe/downloads/`, `daum_cafe/logs/` |
| [media_tools/](media_tools/) | YouTube 영상 저장, 영상 자르기, MP4→MP3 | YouTube: `media_tools/downloads/`. 자르기와 변환은 지정한 출력 경로 또는 원본 옆 |
| [map_tools/](map_tools/) | 카카오맵 캡처, 좌표 변환, 위치 검수 | 각 스크립트에 설정한 CSV·이미지 경로 |
| [pdf_tools/](pdf_tools/) | PDF 페이지 이미지 변환 및 크롭 | `pdf_tools/output/` 또는 지정한 경로 |

저장소 최상위에서 실행 예:
```bash
python daum_cafe/download_mp4_kakaocafe.py '게시글 URL'
python media_tools/download_mp4_youtube.py
python pdf_tools/pdf_to_img_crop.py
```

일부 기존 도구에는 예시용 로컬 입력 경로가 하드코딩되어 있습니다. 실행 전 각 파일 안의 입력 및 출력 경로를 확인하세요. 이미 작업 폴더에 저장한 결과 파일은 자동으로 옮기지 않습니다.
