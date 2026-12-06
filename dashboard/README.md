# Streamlit 주차 일지

## 기본: Community Cloud에서 처리(휴대폰 카메라 → 서버 판정)

카메라 휴대폰이 운영자 주소 `https://<앱>.streamlit.app/?view=camera&key=<토큰>`을 열면 WebRTC(streamlit-webrtc)로 영상을 서버에 보낸다. 서버는 앱 전체에서 하나뿐인 검출기(`st.cache_resource`)로 초당 5프레임을 D 방식(S 단독)으로 판정해 컨테이너의 SQLite에 쓰고, 관람객은 key 없는 기본 주소(고정 QR)에서 결과를 보고, **실시간 영상** 탭에서 서버가 받은 휴대폰 영상(칸 상태 색 포함)을 1초마다 본다. 영상이 5초 안에 들어오면 사이드바 LIVE 옆에 초록 점이 켜진다. 두 번째 휴대폰은 첫 휴대폰이 5초 이상 끊길 때까지 거부된다.

Cloud Secrets 예시(값은 Git에 넣지 않는다):

```toml
PARKING_CAMERA_TOKEN = "16자 이상 임의 문자열"
PARKING_PROCESS_FPS = 5
# 통신사 NAT로 연결이 안 될 때만: TURN 서버(아래 참고)
PARKING_ICE_SERVERS = '[{"urls":["stun:stun.l.google.com:19302"]},{"urls":["turn:<host>:443?transport=tcp"],"username":"<user>","credential":"<pass>"}]'
```

설치·재보정 순서(시연 당일 일찍 와서 한 번, 시연 직전 한 번 더):

1. 휴대폰을 가로로 고정하고(화면 회전 잠금) `?view=camera&key=...`에서 START를 누른다. 설치 전에도 서버는 프레임을 받아 둔다.
2. 다른 기기에서 `?view=admin&key=...`를 열면 서버가 받은 현재 프레임 위에 칸이 그려진다(녹색 빈자리·적색 점유·황색 보류, 2초마다 갱신). 칸이 실제 주차면과 맞는지 본다.
3. 칸이 맞으면 각 칸의 지금 상태(눈으로 본 그대로)와 빈 기준 칸을 고르고 **현재 프레임으로 설치**를 누른다. 노트북 없이 다음 프레임부터 판정한다. 비가 오거나 조명이 바뀌면 같은 방법으로 다시 설치한다.
4. 칸이 맞지 않으면 **현재 프레임 내려받기** → 노트북에서 ROI를 다시 그려 **ROI·설치 JSON 직접 올리기**로 적용한다.
   ```powershell
   .\.venv\Scripts\python.exe -m parking_monitor.live_capture setup --image <내려받은 camera_frame.jpg> --edit-roi
   ```
5. 서버가 재시작(앱이 잠들었다 깨는 경우 포함)돼도 설정이 남게 하려면 관리 화면에서 내려받은 두 JSON을 `configs/dashboard_roi.json`, `configs/dashboard_installation.json`으로 배포 브랜치에 커밋한다. 관리 화면에서 설치·업로드한 값은 컨테이너가 다시 시작되면 사라진다.

`PARKING_CAMERA_TOKEN`이 있으면 관람 화면은 `PARKING_STATUS_URL`(노트북 상태 주소)을 무시하고 이 서버의 판정을 읽는다. Windows의 애플리케이션 제어 정책이 `pylibsrtp` DLL을 막는 PC에서는 로컬 카메라 화면이 열리지 않는다. 이 경우 Cloud에서 확인한다.

TURN이 필요한 경우: 휴대폰 데이터·핫스팟은 통신사 NAT 때문에 STUN만으로 연결되지 않을 수 있다. 카메라 화면에서 START 후 영상이 계속 연결 중이면 TURN을 추가한다. 무료 선택지는 Metered의 Open Relay(가입 후 TURN 사용자명·비밀번호 발급)나 Cloudflare Realtime TURN(Cloudflare 계정 필요)이다. 발급받은 주소·사용자명·비밀번호를 위 `PARKING_ICE_SERVERS`에 넣으면 휴대폰과 서버 양쪽에 같은 설정이 쓰인다.

주의: Community Cloud 앱은 한동안 방문이 없으면 잠든다. 시연 전에 기본 주소를 한 번 열어 깨워 둔다. 휴대폰은 화면이 꺼지면 송출이 멈추므로 자동 잠금을 끈다.

## 예비: 노트북에서 처리

설치할 카메라로 찍은 영상의 프레임에 맞춰 ROI를 지정한다. 프로젝트 ROI JSON을 `configs/dashboard_roi.json`에 저장하고, 모든 칸의 첫 상태를 `{"A01":"free","A02":"occupied"}` 형식의 JSON으로 기록한다. 기준 칸은 이 프레임에서 빈자리로 확인한 칸을 고른다.

```powershell
.\.venv\Scripts\python.exe -m parking_monitor.live_capture install <설치영상.mp4> --frame <프레임번호> --states <처음상태.json> --reference-slot <빈기준칸ID>
.\.venv\Scripts\python.exe -m parking_monitor.live_capture capture
```

설치·재보정은 위의 설치 화면(`live_capture setup`)으로도 할 수 있다. `--image`를 생략하면 수신 중 1초마다 저장되는 마지막 프레임 `results/live/latest.jpg`를 쓴다. 저장하면 이전 설정은 시각이 붙은 사본으로 남고, 실행 중인 `capture`가 파일 변경을 감지해 새 설정으로 다시 시작한다. SQLite는 WAL 모드이며 `heartbeat`(검출 프로세스 생존·마지막 프레임 시각), `slot_state`(칸별 현재 상태), `events`(확정 입출차) 표를 쓴다. 화면은 heartbeat로 '영상 수신 끊김'과 '검출 프로그램 중단'을 구분하고, 끊기면 모든 칸을 보류로 표시한다.

노트북 Streamlit을 관람객 휴대폰에서 열려면 `scripts/demo_tunnel.py`로 Cloudflare 빠른 터널을 붙이고 QR(`results/live/qr.png`)을 만든다. 주소는 실행할 때마다 바뀐다. `cloudflared`는 `winget install --id Cloudflare.cloudflared`로 설치한다.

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
