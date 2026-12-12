# ucsd-study-room

[English](README.md)

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://opensource.org/licenses/MIT)

AI 어시스턴트 또는 터미널에서 UCSD Price Center, Geisel Library, WongAvery Library 스터디룸 예약을 자동화합니다.

**가능한 기능:**

- **검색** -- 날짜, 시간, 위치, 인원으로 빈 방 검색
- **예약** -- 즉시 방 예약
- **취소** -- Price Center는 사유를 선택하여, 도서관 방은 확인 메일의 링크로 취소
- **조회** -- 현재 예약 목록 확인

Claude Code, Codex CLI, Gemini CLI, Cursor 등 MCP 호환 클라이언트에서 사용할 수 있습니다.

### 지원 위치

| 위치                          | 검색 | 예약 | 조회                    | 취소                    |
| ----------------------------- | ---- | ---- | ----------------------- | ----------------------- |
| Price Center Study Room 1-8   | 가능 | 가능 | 가능                    | 가능                    |
| Geisel Library 스터디룸       | 가능 | 가능 | 이 도구로 만든 예약     | 확인 메일의 링크로 취소 |
| WongAvery Library 스터디룸    | 가능 | 가능 | 이 도구로 만든 예약     | 확인 메일의 링크로 취소 |

도서관 방은 30분 단위(시작과 끝이 :00 또는 :30)로만 예약할 수 있고, 도서관의 자체 예약 한도가 적용됩니다.

도서관 사이트에는 본인 예약 목록 페이지가 없어서, 이 도구가 직접 예약한 도서관 방을 따로 기록합니다(`~/.study-room/library_bookings.json`). 도서관 웹사이트에서 직접 만들거나 취소한 예약은 이 기록에 반영되지 않습니다. 메일을 읽을 수 있는 AI 어시스턴트는 도서관 확인 메일의 취소 링크를 넘겨 해당 예약을 정확히 확인할 수 있습니다.

## 빠른 시작

### Claude Code (추천)

플러그인으로 설치 — 수동 설정 없이 바로 사용:

```bash
claude /plugin marketplace add TheoLee021/claude-plugins
claude /plugin install ucsd-study-room
```

MCP 서버는 실행할 때마다 PyPI에서 최신 버전을 받습니다. 플러그인(스킬) 업데이트도 자동으로 받으려면 `/plugin` → **Marketplaces** → `theo-plugins` 선택 → **Enable auto-update**를 켜세요. 수동으로는 `/plugin marketplace update theo-plugins`로 업데이트할 수 있습니다.

터미널에서 계정을 설정하세요:

```bash
# 예약 양식에 들어갈 이름과 이메일
uvx --from ucsd-study-room study-room config --name "이름" --email "you@ucsd.edu"

# UCSD 로그인 (비밀번호 입력 후 Duo Push 전송)
uvx --from ucsd-study-room study-room login
```

`login`은 직접 실행하세요. UCSD 비밀번호를 키보드로 입력받기 때문에 AI 어시스턴트가 대신 실행할 수 없습니다.

끝! Claude에게 물어보세요: *"내일 오후 2시부터 4시까지 스터디룸 예약해줘"*

### 다른 MCP 클라이언트

다른 MCP 호환 AI 어시스턴트(Codex CLI, Gemini CLI, Cursor 등)를 사용 중이라면, 아래 프롬프트를 복사해서 붙여넣기만 하세요:

```
ucsd-study-room MCP 서버를 설치해줘:
1. 실행: uv tool install ucsd-study-room && uvx --from ucsd-study-room playwright install chromium
2. MCP 설정에 "study-room" 추가: {"command": "uvx", "args": ["--from", "ucsd-study-room", "study-room-mcp"]}
3. 실행: study-room config --name "내 이름" --email "MY_EMAIL@ucsd.edu"
4. "study-room login"은 내가 별도 터미널에서 직접 실행하라고 알려줘. 대신 실행하지 말고 비밀번호도 묻지 마.
```

`내 이름`과 `MY_EMAIL@ucsd.edu`를 본인의 이름과 UCSD 이메일로 바꾼 뒤 붙여넣으세요. AI 어시스턴트가 나머지를 처리합니다.

설정이 끝나면 AI 어시스턴트에게 자연어로 요청하세요:

- "내일 오후 2시부터 4시까지 빈 스터디룸 검색해줘"
- "3월 11일 오후 3시부터 5시까지 Price Center Study Room 예약해줘"
- "이번 금요일 오후 1시부터 3시까지 Geisel에서 4명이 쓸 방 찾아서 예약해줘"
- "3월 13일 예약 취소해줘"
- "이번 금요일 Geisel 예약 취소해줘"
- "내 예약 목록 보여줘"

도서관 예약을 취소하려면 도서관 확인 메일의 링크가 필요합니다. 요청받으면 붙여 넣거나, 메일을 읽을 수 있는 어시스턴트가 직접 찾게 하세요.

## 요구 사항

- Python 3.11 이상
- Google Chrome 설치
- Duo Push가 활성화된 UCSD 계정

### 플랫폼 지원

| 플랫폼     | 상태    | 비고                                                                                                  |
| ------- | ----- | --------------------------------------------------------------------------------------------------- |
| macOS   | 완전 지원 | Keychain에 자격 증명 저장                                                                                  |
| Windows | 지원    | Windows Credential Locker에 저장                                                                       |
| Linux   | 지원    | `gnome-keyring` 또는 `kwallet` 필요; 없으면 수동 로그인. `playwright install --with-deps chromium`으로 시스템 의존성 설치 |

## 수동 설치

```bash
uv tool install ucsd-study-room
uvx --from ucsd-study-room playwright install chromium
```

<details>
<summary>대안: pip install</summary>

```bash
pip install ucsd-study-room
playwright install chromium
```

pip를 사용하는 경우, MCP 서버를 다음과 같이 설정하세요:

```json
{
  "study-room": {
    "command": "study-room-mcp"
  }
}
```

</details>

### 업데이트

```bash
study-room update
```

또는 수동: `uv tool install ucsd-study-room@latest`

## 초기 설정

**1. 연락처 설정 (예약 전 필수):**

```bash
study-room config --name "이름" --email "you@ucsd.edu"
```

**2. UCSD 계정으로 로그인 (최초 1회):**

```bash
study-room login
```

UCSD SSO 자격 증명을 입력하고, 휴대폰에서 Duo Push 알림을 승인하세요. 로그인은 헤드리스 브라우저에서 진행되어 창이 열리지 않습니다. 세션과 자격 증명이 저장됩니다.

비밀번호는 터미널에서 키보드로만 입력받습니다. `--password` 옵션이 없고 파이프로도 넣을 수 없어서, 셸 기록이나 AI 어시스턴트의 대화 기록에 남지 않습니다.

## MCP 서버 설정

MCP 서버는 stdio로 통신하며, MCP를 지원하는 모든 클라이언트에서 사용할 수 있습니다. 클라이언트의 MCP 설정에 다음을 추가하세요:

```json
{
  "study-room": {
    "command": "uvx",
    "args": ["--from", "ucsd-study-room", "study-room-mcp"]
  }
}
```

### 호환 클라이언트

| 클라이언트                                   | 유형          | 설정 위치         |
| --------------------------------------- | ----------- | ------------- |
| Claude Code / Codex CLI / Gemini CLI    | CLI         | 각 CLI의 설정 파일  |
| Claude Desktop / Codex Desktop          | Desktop App | 각 앱의 설정       |
| Cursor / Windsurf / Antigravity / Cline | IDE         | 각 IDE의 MCP 설정 |

설정 완료 후 자연어로 예약을 관리할 수 있습니다:

- "내일 오후 2시부터 4시까지 빈 스터디룸 검색해줘"
- "3월 11일 오후 3시부터 5시까지 Price Center Study Room 3 예약해줘"
- "3월 13일 예약 취소해줘"
- "이번 금요일 오후에 빈 방 있어?"

### MCP 도구

| 도구                     | 설명                            |
| ---------------------- | ----------------------------- |
| `search_rooms`         | 날짜와 시간 범위로 빈 방 검색 (위치, 인원 지정 가능) |
| `book_room`            | 모든 위치의 특정 방 예약 (`search_rooms` 후 사용)    |
| `cancel_reservation`   | Price Center 예약은 ID 또는 날짜와 사유로, 도서관 예약은 취소 링크로 취소 |
| `my_events`            | 모든 위치의 현재 예약 목록 조회. 취소 링크로 도서관 예약 확인, 지난 예약 조회 가능 |
| `login`                | UCSD 로그인 상태를 확인하고 저장된 자격 증명으로 갱신 (SSO + Duo Push). 비밀번호를 받지 않음: 첫 로그인은 터미널의 `study-room login` |

## CLI 사용법

### 명령어

| 명령어                        | 설명                                                |
| -------------------------- | ------------------------------------------------- |
| `study-room login`         | SSO 로그인 + Duo Push (헤드리스)                                |
| `study-room search`        | `--date`, `--start`, `--end` 옵션으로 빈 방 검색, `--location`, `--people`로 범위 좁히기 |
| `study-room search --book` | 검색 후 대화형으로 예약                                     |
| `study-room cancel`        | 대화형 또는 `--date`, `--reason` 옵션으로 예약 취소. 도서관 예약은 `--link` |
| `study-room events`        | 모든 위치의 현재 예약 목록 조회. `--past`로 지난 도서관 예약 추가 |
| `study-room config`        | 사용자 정보 확인/설정 (`--name`, `--email`, `--attendees`) |
| `study-room status`        | 현재 세션 유효 여부 확인                                    |
| `study-room update`        | PyPI에서 최신 버전으로 업데이트                              |

### 예시

**빈 방 검색:**

```bash
study-room search --date 2026-03-11 --start 15:00 --end 17:00
```

**한 위치에서 인원에 맞는 방 검색:**

```bash
study-room search --date 2026-03-11 --start 15:00 --end 17:00 --location geisel --people 4
```

`--location`은 `price_center`, `geisel`, `wongavery` 중 하나입니다. 생략하면 모든 위치를 검색합니다.

**검색 후 예약:**

```bash
study-room search --date 2026-03-11 --start 15:00 --end 17:00 --book
study-room search --date 2026-03-11 --start 15:00 --end 17:00 --location wongavery --book
```

**예약 조회:**

```bash
study-room events                              # 모든 위치의 현재 예약
study-room events --past                       # 지난 도서관 예약과 취소된 예약도 함께
```

**예약 취소:**

```bash
study-room cancel                              # 대화형 선택
study-room cancel --date 2026-03-13            # 날짜 지정 (사유 선택 프롬프트)
study-room cancel --date 2026-03-13 --reason "Changed Date"
study-room cancel --link "https://ucsd.libcal.com/equipment/cancel?id=..."   # 도서관 예약
```

도서관 예약은 도서관 확인 메일의 "To cancel this booking visit" 링크로 취소합니다. 대화형 목록에서 도서관 예약을 고르면 이 링크를 묻습니다.

## 작동 방식

1. **브라우저 자동화** -- Playwright와 실제 Chrome(`channel="chrome"`)을 헤드리스 모드로 사용하여 로그인하고, EMS Cloud 예약 시스템(Price Center)과 LibCal 예약 양식(도서관)을 조작
2. **인증** -- UCSD SAML SSO 페이지로 이동, 자격 증명 입력, Duo Push 승인 대기. Duo의 "이 기기 신뢰" 화면까지 포함해 전 과정이 헤드리스로 진행
3. **세션 관리** -- 인증 후 쿠키와 브라우저 저장 상태를 `~/.study-room/`에 저장. `keyring` 라이브러리를 통해 시스템 키링에 자격 증명 저장. 세션 유효 기간 7일
4. **자동 재로그인** -- 검색/예약 중 세션 만료 시 시스템 키링에서 자격 증명을 로드하여 같은 헤드리스 브라우저에서 Duo Push로 재인증
5. **방 검색 (Price Center)** -- EMS 예약 페이지로 이동, 날짜와 시간 입력, EMS가 보내는 검색 요청의 응답에서 가용 여부를 읽음. 같은 날 이미 예약이 있어 막힌 빈 방도 함께 찾음. 응답을 읽지 못하면 페이지의 예약 버튼으로 대신 판단
6. **예약 (Price Center)** -- 선택한 방의 장바구니 버튼 클릭, 예약 양식(이름, 이메일, 약관) 작성 후 제출
7. **취소 (Price Center)** -- My Events로 이동, 예약 링크 클릭, 취소 사유 드롭다운 선택 후 취소 확인
8. **도서관 방** -- Geisel과 WongAvery 방은 EMS가 아니라 도서관의 LibCal 사이트에서 가져옴. 검색은 LibCal의 공개 가용 데이터를 읽으므로 로그인과 브라우저가 필요 없음. 예약은 시간을 선택한 뒤 같은 UCSD SSO 세션으로 헤드리스 브라우저에서 로그인하여 LibCal 예약 양식을 제출. 확인된 예약은 로컬 기록에 남고 `events`가 이 기록을 보여줌. 조회 전에 LibCal의 공개 가용 데이터와 대조해 그 시간이 다시 비어 있으면 취소된 것으로 표시. 취소는 취소 링크의 페이지를 읽고 취소 요청을 보내며 로그인과 브라우저가 필요 없음

## 설정

설정은 `~/.study-room/config.yaml`에 저장됩니다. 기본 대상은 Price Center Study Room 1~8입니다.

```yaml
name: "이름"
email: "you@ucsd.edu"
default_attendees: 1
rooms:
  - Price Center Study Room 1
  - Price Center Study Room 2
  - Price Center Study Room 3
  - Price Center Study Room 4
  - Price Center Study Room 5
  - Price Center Study Room 6
  - Price Center Study Room 7
  - Price Center Study Room 8
```

## 기여

기여를 환영합니다:

1. 저장소를 포크합니다
2. 기능 브랜치를 만듭니다 (`git checkout -b feature/your-feature`)
3. 변경 사항을 커밋합니다
4. 브랜치에 푸시하고 Pull Request를 엽니다

제출 전 기존 테스트가 통과하는지 확인해 주세요.

## 라이선스

이 프로젝트는 MIT 라이선스로 배포됩니다. 자세한 내용은 [LICENSE](LICENSE)를 참조하세요.
