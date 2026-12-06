# 현황판 디자인·움직임 참고 출처

주차 일지 화면(`dashboard/paper.py`, `dashboard/paper.css`)에서 참고한 자료와 각 자료에서 가져온 것을 기록한다. 원칙은 **부드러운 움직임과 자연스러움**이다. 아래 자료에서 코드를 복사하지 않았다. 생각과 수치만 참고해 이 프로젝트에 맞게 다시 작성했다. 글꼴은 각 저장소의 배포 파일을 jsDelivr로 불러오며, 글꼴 파일은 이 저장소에 넣지 않는다.

조사일: 2026-12-06

## 글꼴

| 글꼴 | 출처 | 라이선스 | 쓰는 곳 |
| --- | --- | --- | --- |
| Pretendard Variable 1.3.9 | GitHub [orioncactus/pretendard](https://github.com/orioncactus/pretendard) · 불러오는 파일 `https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css` | SIL OFL 1.1 (Copyright (c) 2021 Kil Hyung-jin, Reserved Font Name Pretendard) | 본문·제목·큰 숫자. 숫자는 `tnum`(고정폭 숫자)으로 써서 자리가 흔들리지 않게 함 |
| JetBrains Mono 2.304 | GitHub [JetBrains/JetBrainsMono](https://github.com/JetBrains/JetBrainsMono) · `fonts/webfonts/JetBrainsMono-Regular.woff2`, `-Medium.woff2` | SIL OFL 1.1 ([OFL.txt](https://github.com/JetBrains/JetBrainsMono/blob/master/OFL.txt)) | 시각, 칸 번호, 브랜드 부제 등 숫자·영문만 있는 곳(한글 글리프가 없어 한글 문장에는 쓰지 않음) |

두 글꼴 모두 상업적 사용과 웹 임베딩을 허용한다. 글꼴을 고치거나 다시 배포하지 않으므로 예약 글꼴 이름 조항에 걸리지 않는다. 라이선스 원문은 위 저장소에서 확인했다(2026-12-06 jsDelivr로 `LICENSE`, `OFL.txt` 응답 200 확인).

## 움직임

| 적용한 곳 | 참고한 것 | 출처 | 가져온 것 / 다르게 한 것 |
| --- | --- | --- | --- |
| 빈자리 수 자릿수별 롤링 | Number Flow (Maxwell Barvian, MIT) | GitHub [barvian/number-flow](https://github.com/barvian/number-flow) | **바뀐 자릿수만** 0~9 띠를 굴려 이동시키고, 자릿수가 늘거나 줄면 폭이 자연스럽게 열리고 닫히는 방식을 참고했다. 라이브러리는 쓰지 않았다. Streamlit이 HTML을 통째로 바꾸므로 이전 값→새 값을 CSS 변수(`--from`, `--to`)로 넘기고 CSS 키프레임만으로 구현했다. |
| 스프링 이징(`--spring-gentle`, `--spring-bouncy`) | CSS `linear()`로 스프링을 근사하는 방법 | Chrome 문서 [The CSS linear() easing function](https://developer.chrome.com/docs/css-ui/css-linear-easing-function), GitHub [okikio/spring-easing](https://github.com/okikio/spring-easing) | 스프링 곡선을 여러 점으로 표본화해 `linear()`에 넣는 방식을 참고했다. 값은 직접 감쇠 진동식(질량 1, 강성 170·감쇠 26 → 0.70초·넘침 0%; 강성 260·감쇠 22 → 0.64초·넘침 5.3%)으로 32점을 계산해 만들었다. `linear()`를 모르는 브라우저는 `cubic-bezier` 대체값을 쓴다. |
| 등장·전환 곡선(`--ease-emph`, `--ease-std`) | Material 3 모션 토큰 | GitHub [material-components-android · Motion.md](https://github.com/material-components/material-components-android/blob/master/docs/theming/Motion.md), Flutter [Easing.emphasizedDecelerate](https://api.flutter.dev/flutter/material/Easing/emphasizedDecelerate-constant.html) | 들어오는 요소에 emphasized decelerate `cubic-bezier(.05,.7,.1,1)`, 상태 변화에 standard `cubic-bezier(.2,0,0,1)`를 쓴다. |
| 첫 화면 순차 등장, 키프레임 fade-in-up | Streamlit 커스텀 CSS 예제 | GitHub [Sven-Bo/streamit-css-styling-demo](https://github.com/Sven-Bo/streamit-css-styling-demo), Streamlit 포럼 [Custom Styling](https://discuss.streamlit.io/t/custom-styling/119955) | `st.container(key=...)`가 만드는 `.st-key-*` 클래스로 Streamlit 요소를 꾸미는 방법과, 키프레임으로 요소를 부드럽게 나타내는 방법을 참고했다. 등장 간격(60ms)과 거리(0.6rem)는 직접 정했다. |
| 카드형 사이드바·지표 카드 구성 | Streamlit 카드 스타일 예제 | GitHub [EvobyteDigitalBiology/st-styled](https://github.com/EvobyteDigitalBiology/st-styled), [streamlit-extras metric cards](https://arnaudmiribel.github.io/streamlit-extras/extras/metric_cards) | 둥근 카드, 얇은 테두리, 호버 시 살짝 떠오르는 지표 카드 구성을 참고했다. |
| 점유율 링 채우기 | CSS 사용자 속성 등록 | MDN [@property](https://developer.mozilla.org/docs/Web/CSS/@property) | `--occupied`, `--hold-end`를 백분율로 등록해 conic-gradient가 직전 비율에서 새 비율로 보간되게 했다. |
| 기록 줄 열림 | grid 행 높이 보간 | MDN [grid-template-rows](https://developer.mozilla.org/docs/Web/CSS/grid-template-rows) | 새 기록 줄을 `0fr → 1fr`로 열어 높이를 몰라도 자연스럽게 펼친다. |
| 동작 줄이기 | 접근성 미디어 쿼리 | MDN [prefers-reduced-motion](https://developer.mozilla.org/docs/Web/CSS/@media/prefers-reduced-motion) | 사용자가 동작 줄이기를 켜면 모든 애니메이션을 끄고 최종 상태만 보인다. |

## Streamlit에서 부드럽게 보이게 한 방법(이 프로젝트에서 직접 정한 것)

- 현황판은 1초마다 다시 그려지고, 내용이 바뀌면 HTML이 통째로 교체된다. 그래서 세션마다 **직전에 보여준 값**(빈자리 수, 막대 비율, 칸 상태, 링 비율, 본 기록)을 `st.session_state`에 기억한다. 바뀐 요소에만 애니메이션 클래스를 붙이고, 그대로인 요소는 움직이지 않는다.
- 모든 전환 애니메이션은 0.8초 안에 끝나게 해서 다음 갱신 전에 마무리된다.
- 계속 깜빡이는 표시(LIVE 점, 판정 대기 반짝임)는 HTML이 다시 그려져도 박자가 끊기지 않도록 현재 시각으로 계산한 음수 `animation-delay`를 붙인다.
- 본문 머리의 시각은 분 단위로 표시해 불필요한 교체를 줄였다. 초 단위 갱신 시각은 사이드바 "마지막 갱신"에 남겼다.
- 배경 색에는 전환 효과를 넣지 않았다. HTML이 교체되는 순간 `:root:has(.theme-light)` 판정이 잠깐 풀리면 전환이 매번 다시 시작돼 라이트 모드 배경이 어둡게 남는 것을 확인했다(2026-12-06 로컬 확인).
- `st.html`은 DOMPurify로 정화되며, CSS 안에 `<percentage>`처럼 태그로 보이는 글자가 있으면 style 전체가 지워진다. 그래서 `@property`의 `syntax`는 CSS 이스케이프 `"\3c percentage>"`로 썼다.
- 호버로 떠오르는 효과는 터치 기기(`hover: none`)에서 끈다.
- 붉은 강조색은 빈자리 수(지금 바로 댈 수 있는 자리) 숫자에만 쓴다. 점유 막대·링·칸, 현재 메뉴, 머리 밑줄, 새 기록 표시는 글자색(잉크)과 회색 단계로만 구분한다(2026-12-06 도훈 요청).
