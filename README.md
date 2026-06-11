# 영상 아카이브 콘솔

브라우저에서 영상을 업로드하면 AI 파이프라인(Whisper 전사 → GPT-5.5 자막 교정 → Vision 장면 분석·금칙 검수)이 분석하고, SQLite(FTS5) + ChromaDB 이중 저장소에 영속 색인하여 하이브리드 검색을 제공합니다.

## 요구 사항

- Python 3.12+ (3.14 확인됨), ffmpeg/ffprobe (PATH에 있어야 함)
- OpenAI API 키, (선택) 텔레그램 봇 토큰

## 설치 및 실행

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# .env 작성 (.env.example 참고)
Copy-Item .env.example .env   # 후 키 입력

.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```

브라우저에서 http://127.0.0.1:8000 접속.

## 구성

- `config.yaml` — 모델 ID, 프레임 간격/상한, RRF 파라미터, **금칙 카테고리**(코드 수정 없이 변경 가능). 각 카테고리에 「방송심의에 관한 규정」 근거 조항(`legal_basis`)이 매핑되어 Vision 검수 프롬프트와 보고서에 인용됨
- `.env` 또는 `.env.local` — `OPENAI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, (선택) `OPENAI_MODEL`(config.yaml의 chat 모델을 덮어씀). `.env.local`이 `.env`보다 우선
- `data/` — 모든 영속 데이터 (SQLite, Chroma, 업로드 원본, 프레임, 보고서). 삭제하면 초기화.

## 검색 모드

| 모드 | 동작 |
|---|---|
| hybrid | FTS5 키워드 + 벡터 의미 검색을 RRF로 융합 |
| keyword | FTS5(BM25)만. 3자 미만 키워드는 LIKE 폴백 |
| vector | 임베딩 유사도만 |
| filter | GPT/FTS/벡터 없이 순수 메타데이터 필터 (영상/타입) |

모든 결과에 출처(키워드/벡터/둘 다)와 "왜 나왔는지" 설명이 붙습니다.

## 동작 특성

- 파이프라인은 스테이지별 실패 격리 — 한 단계가 실패해도 가능한 범위까지 색인 (예: 음성 없는 영상도 장면은 색인됨)
- 서버 재시작 시 미완료 영상은 자동으로 대기열에 재적재
- API 클라이언트는 첫 사용 시점에 지연 초기화 — 키 없이도 서버 기동/업로드/필터 검색 가능
- 텔레그램: 금칙 감지 시 즉시 경고 + 색인 완료 시 요약 (토큰 미설정 시 조용히 생략)

## 시드 데이터 (개발용)

```powershell
.\.venv\Scripts\python.exe -m app.search --seed          # 더미 세그먼트 10건
.\.venv\Scripts\python.exe -m app.search --seed --embed  # + 임베딩까지 (API 키 필요)
```
