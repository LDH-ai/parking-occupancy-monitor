# Streamlit 주차 일지

## 노트북에서 실행

설치할 카메라로 찍은 영상의 프레임에 맞춰 ROI를 지정한다. 프로젝트 ROI JSON을 `configs/dashboard_roi.json`에 저장하고, 모든 칸의 첫 상태를 `{"A01":"free","A02":"occupied"}` 형식의 JSON으로 기록한다. 기준 칸은 이 프레임에서 빈자리로 확인한 칸을 고른다.

```powershell
.\.venv\Scripts\python.exe -m parking_monitor.live_capture install <설치영상.mp4> --frame <프레임번호> --states <처음상태.json> --reference-slot <빈기준칸ID>
.\.venv\Scripts\python.exe -m parking_monitor.live_capture capture
```

노트북의 `.streamlit/secrets.toml`에 `PARKING_VIEW_URL`로 송출의 VDO.Ninja VIEW 주소를 설정하고, 수신 화면 `http://127.0.0.1:8767/`을 같은 노트북에서 열어둔다. 저장 기준과 처음 상태는 `results/live/installation.json`에서 불러온다. ROI가 바뀌면 새 설치 설정을 생성한다.

D 방식은 S 점수가 사건 기준점 대비 1.5배 이상 오르거나 1/1.5 이하로 내려간 상태가 2초간 지속되는지 본다. 10분이 지나면 기준 칸이 계속 빈자리로 판정되고 움직임과 점수 변화가 작은 프레임에서 기준을 갱신한다. 현재 칸별 상태와 확정 입출차 기록은 `results/live/parking.sqlite3`에 함께 저장된다. Streamlit은 2초마다 상태를 확인하고, 마지막 프레임이 5초 이상 지난 경우 판정 대기를 표시한다.

```powershell
.\.venv\Scripts\python.exe -m pip install --no-build-isolation -e '.[streamlit]'
.\.venv\Scripts\python.exe -m streamlit run dashboard/streamlit_app.py
```

## Streamlit Community Cloud

- 저장소와 배포 브랜치의 메인 파일 `dashboard/streamlit_app.py`를 선택한다. Python 3.12와 같은 폴더의 `requirements.txt`를 사용한다.
- 배포된 앱이 노트북의 상태를 보려면 노트북의 `live_capture status`가 제공하는 `/status`에 연결 가능한 HTTPS 주소가 필요하다. 상태 서버는 영상이나 이미지 없이 현재 판정과 입출차 기록만 반환한다.
- 노트북과 Community Cloud Secrets에 같은 `PARKING_STATUS_TOKEN`(32자 이상)을 설정한다. Cloud Secrets의 `PARKING_STATUS_URL`에는 HTTPS `/status` 주소를 설정한다. 노트북의 카메라 수신 및 상태 서버가 실행되는 동안 결과가 갱신된다.
- `PARKING_VIEW_URL`을 Cloud Secrets에도 지정하면 영상 탭을 연 방문자가 송출을 볼 수 있다. Git에는 ROI JSON을 올리고, VIEW 주소와 토큰은 Secrets에 둔다.

[Community Cloud 배포 문서](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy)
