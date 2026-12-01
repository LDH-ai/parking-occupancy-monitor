# Streamlit 주차 일지 배포

[공개 현황판](https://ldhai-parking-monitor.streamlit.app/)은 `LDH-ai/parking-occupancy-monitor`의 `deploy-streamlit` 브랜치를 사용한다. Community Cloud 진입점은 `dashboard/streamlit_app.py`이며 Python 3.12와 [앱 의존성](requirements.txt)을 사용한다. [Community Cloud 배포 문서](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)

## 설정 위치

| 설정 | 노트북 | Streamlit Community Cloud |
| --- | --- | --- |
| `PARKING_VIEW_URL` | VDO.Ninja 단일 VIEW 주소 | 공개 영상 탭을 사용할 때만 설정 |
| `PARKING_STATUS_TOKEN` | 32자 이상의 상태 조회 토큰 | 노트북과 같은 토큰 |
| `PARKING_STATUS_URL` | | 외부에서 접근 가능한 HTTPS `/status` 주소 |

노트북은 `.streamlit/secrets.toml`에 설정한다. Community Cloud는 앱 설정의 **Secrets**에 입력한다. [설정 예시](../.streamlit/secrets.example.toml)

## 노트북 검출 및 현황판 연결

노트북에서 [프로젝트 설치](../README.md#설치와-빠른-실행)를 먼저 마친다.

1. 설치할 카메라 프레임에 맞춰 [ROI 형식](../docs/guides/roi.md)으로 `configs/dashboard_roi.json`을 만든다. 첫 상태는 모든 칸의 ID를 키로 사용해 `results/live/initial-states.json`에 저장한다. 각 값은 `free` 또는 `occupied`다. 빈 기준 칸은 설치 프레임에서 사람이 확인한다.
2. 저장소 루트에서 설치 영상을 사용해 검출기 설정을 만든 뒤 수신기를 실행한다. 예시의 프레임 번호와 기준 칸 ID는 실제 설치 입력에 맞춘다.

```powershell
.\.venv\Scripts\python.exe -m parking_monitor.live_capture install results/live/setup.mp4 --frame 0 --states results/live/initial-states.json --reference-slot A01
.\.venv\Scripts\python.exe -m parking_monitor.live_capture capture
```

3. 같은 노트북에서 [영상 수신 화면](http://127.0.0.1:8767/)을 열어 둔다. 다른 터미널에서 상태 서버를 실행하고, 이 서버의 `/status`를 HTTPS로 연결한 주소를 Cloud Secrets에 설정한다.

```powershell
.\.venv\Scripts\python.exe -m parking_monitor.live_capture status --port 8768
```

노트북 검출기는 `results/live/parking.sqlite3`에 판정과 확정 입출차를 기록한다. Cloud는 칸 ID, 상태, 입출차 기록을 2초마다 조회한다. 카메라 프레임을 받을 수 없거나 마지막 판정이 5초 이상 지나면 현황을 `-`로 표시한다. `PARKING_VIEW_URL`을 Cloud Secrets에 입력한 경우 영상 탭에서 방문자에게 송출이 보인다.

## 로컬 대시보드 확인

[프로젝트 설치](../README.md#설치와-빠른-실행)를 마친 뒤 저장소 루트에서 실행한다. 같은 노트북에서 검출기가 구동 중이면 기본 SQLite 파일을 읽는다.

```powershell
.\.venv\Scripts\python.exe -m pip install --no-build-isolation -e '.[streamlit]'
.\.venv\Scripts\python.exe -m streamlit run dashboard/streamlit_app.py
```

## 검출 설정

[동결 설정](../configs/frozen_final.json)의 D 방식은 S 점수가 사건 기준점의 1.5배 이상 또는 1/1.5 이하인 상태가 2초간 유지되는지 확인한다. 설치 후 기준 갱신은 10분이 지나고 저장 기준 칸이 빈자리로 확인될 때 가능하다. ROI·설치 영상·초기 상태·SQLite 파일은 노트북에서 관리한다.
