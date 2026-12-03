# 로컬·클라우드 연결과 재시작

로컬 Codex는 STDIO MCP로 크롤러를 실행한다. ChatGPT·Codex Cloud가 같은 PC 보관함을 사용하려면 **인증 HTTP 서버 + 비공개 MCP 터널**을 실행한다. PC가 켜져 있고 네트워크가 연결되어 있어야 한다.

## Windows에서 다시 실행

PowerShell 7(`pwsh`)을 사용하며 명령은 저장소 루트 기준이다. 이미 실행 중인 서버·터널은 중복으로 시작하지 않는다.

첫 터미널에서 HTTP 서버를 실행한다.

```powershell
pwsh -File .\windows\run-http.ps1
```

두 번째 터미널에서 기존 터널 설정을 확인하고 실행한다.

```powershell
pwsh -NoProfile -File .\windows\run-tunnel.ps1 -Action Check
pwsh -NoProfile -File .\windows\run-tunnel.ps1 -Action Run
```

`Run`은 해당 터미널에서 계속 실행된다. Ctrl+C로 중지할 수 있다. 실행 정책을 우회하거나 방화벽을 개방할 필요는 없다. 이 저장소에는 재부팅 자동 시작 서비스가 설정되어 있지 않다.

## 새 컴퓨터의 설정

저장소 복제만으로 기존 인증값과 터널 클라이언트가 옮겨지지는 않는다.

1. [README 설치 절차](../README.md)를 완료한다. 새 PC의 HTTP 토큰은 로컬 `.env`에 저장한다.
2. [공식 tunnel-client 릴리스](https://github.com/openai/tunnel-client/releases)에서 운영체제에 맞는 클라이언트를 받고 공식 체크섬을 검증한다. Windows 실행기는 `.tools/tunnel-client-v0.0.21/bin/tunnel-client.exe`를 기본으로 찾는다. 다른 설치 경로는 `-TunnelClient`로 전달한다.
3. `.tools/tunnel/`를 만들고 `configs/tunnel.env.example`을 `tunnel.env`로 복사한다. 파일이 이미 있으면 덮어쓰지 않는다.
4. 실제 `CONTROL_PLANE_TUNNEL_ID`, 실행 주체의 `CONTROL_PLANE_API_KEY`를 로컬 파일에 입력한다. `MCP_SERVER_URL`은 기본 `http://127.0.0.1:8765/mcp/`를 사용한다.
5. 터널에 사용하는 Platform organization과 ChatGPT workspace가 연결되어 있는지 확인한다. 실행용 키는 필요한 **Tunnels Read + Use** 권한으로 제한한다.

```powershell
New-Item -ItemType Directory -Force .\.tools\tunnel | Out-Null
if (-not (Test-Path -LiteralPath .\.tools\tunnel\tunnel.env)) {
    Copy-Item .\configs\tunnel.env.example .\.tools\tunnel\tunnel.env
}
```

키를 저장소·채팅·PR에 붙여 넣지 않는다. 같은 터널을 두 PC에서 동시에 실행하는 동작은 검증하지 않았다. 기존 PC에서 옮길 때는 한쪽을 중지하거나 별도 터널·플러그인을 구성한다. 계정 측 생성은 이 실행기가 자동 수행하지 않는다.

## 확인 범위

- `Check`: 파일·설정·실행 파일 검증만 한다. 네트워크를 사용하지 않아 `cloud_connected=false`가 정상이다.
- `Doctor`: 터널 서비스와 로컬 MCP 서버를 진단한다.
- `windows/check-http.ps1`: HTTP 인증과 도구·보관 본문을 확인한다. 새 보관함이 비어 있으면 본문 검사는 실패할 수 있다.
- `/readyz`: 터널 프로세스의 현재 준비 상태이며 포트는 실행 로그에서 확인한다.
- 최종 확인: 실제 ChatGPT 또는 Codex Cloud 대화에 플러그인을 연결하고 `search_archive` → `read_archive`를 호출한다. 새 수집은 `search_literature`와 선택한 원문 읽기를 별도로 확인한다.
- 도구를 추가·변경한 뒤: HTTP 서버를 재시작하고 [ChatGPT Plugins](https://chatgpt.com/plugins)에서 해당 플러그인을 **Refresh**한다. 도구별 스위치가 있으면 새 도구가 켜졌는지 확인하고 새 대화에서 호출한다. 갱신 전 ChatGPT는 새 도구를 "노출되지 않음"으로 거부하거나 자체 웹 검색으로 대신 답할 수 있다. 응답 내용이 아니라 서버 창의 `POST /mcp/` 기록이나 도구 고유 결과로 호출 여부를 판단한다. [Refresh 안내](https://developers.openai.com/apps-sdk/deploy/connect-chatgpt)

```powershell
pwsh -NoProfile -File .\windows\run-tunnel.ps1 -Action Doctor
```

개인 플러그인의 연결 방식은 Tunnel이다. 계정·workspace 인증은 비공개 터널이 수행하고 로컬 HTTP 구간에는 실행기가 `.env`의 Bearer를 주입한다. 앱 설정의 `No authentication`을 공개 HTTP 무인증 구성으로 해석하지 않는다. 기존 Origin 차단과 로컬 경로 차단은 유지한다. [공식 터널 안내](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels), [커스텀 MCP 연결](https://developers.openai.com/api/docs/guides/custom-mcp-server)

## 개발 PC에서 확인한 이력

2026-12-03에는 PR #1 반영 후 새 도구가 "노출되지 않음"으로 거부됐고, 위 갱신 절차를 안내한 뒤 ChatGPT에서 `list_news_outlets` 실제 호출(등록 30곳)을 확인했다.

2026-12-01에 ChatGPT Chat·웹 Work와 별도의 Codex Cloud 환경에서 실제 호출을 확인했다. Codex Cloud의 원본 응답은 `provider=cloud`, `running`, `connected`였으며 보관함 본문 1,716자가 로컬 SHA256과 일치했다. 이 결과는 새 clone이나 다른 계정의 연결을 보장하지 않는다.

일부 `server/discover` 요청에서 HTTP 400 경고가 관찰됐지만 실제 자료원·보관함 도구 호출은 완료됐다. 해당 응답 본문을 확보하지 않아 정확한 원인은 확정하지 않았다. 상세 계정·프로세스·연결 증거는 원래 개발 PC에 로컬로 보존한다.

별도 Linux 서버에 크롤러 자체를 배포하는 구성은 이 문서의 로컬 터널과 다르다. 네트워크 프록시·DNS 정책, 지속 보관함, 인증을 그 환경에서 검증해야 한다.
