# agent-staff：Agent 員工管理

把各家**免費** AI 模型（OpenRouter、Groq、Gemini API……）當成「員工」：派題目給它們回答、上網查資料、整理文字。
它們**碰不到你電腦上的任何東西**——不是靠叮嚀，而是架構上就做不到。

> Manage free AI models as "staff" through their APIs only: they answer questions and do web research, but can never touch your machine — by design, not by instruction.

## 為什麼安全

```
你／主管 agent ──題目檔──▶ ask.py ──HTTPS──▶ 各家 API（模型在雲端跑）
                                ◀──文字──
               ◀──答案檔──
```

| 原則 | 怎麼做到 |
|---|---|
| 員工不在你的電腦上 | 模型在各家伺服器上跑；你電腦上只有 `ask.py`（約 200 行、只用 Python 標準函式庫，可以整份讀完審查） |
| 回答只是文字 | `ask.py` 把回答原樣存檔，**絕不執行**、不解析成指令、不拿來決定檔案路徑（測試用「惡意回答」驗證） |
| 只寫指定的地方 | 只寫呼叫者用 `--out` 指定的檔案，和 `runs/`（用量、紀錄） |
| 只連指定的網址 | 只連 `providers.json` 列出的 https 網址 |
| 金鑰不外洩 | 金鑰存在 macOS 鑰匙圈，執行時才讀；不寫進檔案、紀錄、畫面；錯誤訊息不印回應內容 |
| 公開 repo 不放機密 | `runs/`（題目、回答、用量）不進版控；`tools/check_secrets.py` 擋下像金鑰的字串 |

和「在電腦上裝 agent 程式（Gemini CLI、OpenClaw……）再用設定限制權限」不同：那些程式跑在你的帳號底下，限制只是它自己的設定，設定錯或程式有 bug 就失效，所以需要 VM 或容器隔離。這裡的員工本來就沒有能動你電腦的手。

**剩下的風險**（架構擋不掉，要靠流程）：
- 網頁或模型的內容可能是錯的、甚至夾帶給 AI 的指令 → 回答只當參考資料；重要內容要逐字核對原文。
- 免費方案多半會拿輸入去訓練模型 → **分級制度**：每個任務定等級（0 公開～3 機密）、每家員工定信任等級（A／B／C），程式只派給信任夠的員工，等級 3 一律不派。見 [docs/分級制度.md](docs/分級制度.md)。
- 額度、模型名稱常常改 → `providers.json` 記最後確認日，額度用完自動換下一家。

## 快速開始

1. 申請金鑰（免費、不用信用卡）並存進鑰匙圈：見 [docs/金鑰設定.md](docs/金鑰設定.md)。
2. 寫題目檔，派工：
   ```
   python3 ask.py 題目.md --out 答案.md --level 1  # 一般問答，依 providers.json 順序輪流；--level 是任務等級（預設 2，見 docs/分級制度.md）
   python3 ask.py 題目.md --out 答案.md --search   # 要上網查，只派給有搜尋功能的來源
   python3 ask.py --web "關鍵字" --domains fda.gov.tw   # 網頁搜尋（搜尋服務 Tavily，不是 AI），只回標題、網址、摘要
   python3 ask.py --status                         # 今天各來源用了多少、哪家沒有金鑰
   ```
3. 答案檔最後會寫是哪一家、哪個模型回答的；有上網查的會列出搜尋來源。

### 收件匣模式（讓主管 agent 自己派工）

研究這類「派工 → 審核 → 再派工」來回很多次的工作，不要一題一題人工執行：在本機開一個終端機執行

```
python3 ask.py --watch
```

之後主管 agent（例如在 VM 裡、讀不到鑰匙圈的 Claude）只要把題目寫進 `runs/queue/<題號>.json`：

```json
{"prompt": "題目全文", "search": false, "provider": null, "system": null}
```

常駐程式會自動回答，寫出 `<題號>.answer.md`（失敗寫 `<題號>.error.txt`），題目移到 `done/`。
金鑰一樣只在鑰匙圈；常駐程式只讀這個資料夾的題目、只寫回答，不執行任何內容。電腦睡眠或關掉視窗就會停，重開再執行一次即可。

## 目前的員工（2026-12-11）

AI 員工 5 家（Groq、OpenRouter、Gemini API、Cohere、Cloudflare Workers AI）＋搜尋服務 1 家（Tavily）。
Mistral 停用（沒有免費 API）、NVIDIA 暫停（帳號待驗證）。各家實測結果與踩過的坑見 [docs/實測紀錄.md](docs/實測紀錄.md)；其他服務為什麼沒有加入，見 [docs/免費服務清單.md](docs/免費服務清單.md)。

## 檔案

| 檔案 | 內容 |
|---|---|
| `ask.py` | 派工程式 |
| `providers.json` | 各家來源（AI 模型與搜尋服務）：網址、模型、每天上限、資料政策、國家、最後確認日 |
| `docs/分級制度.md` | 任務等級、員工信任等級、誰能接什麼任務、註冊用哪個信箱 |
| `docs/免費服務清單.md` | 哪些免費服務能用、不能用、不敢用（含最後查證日期） |
| `docs/金鑰設定.md` | 申請金鑰、存進鑰匙圈、確認 |
| `docs/新增來源.md` | 加一家新來源的步驟與審查清單 |
| `docs/實測紀錄.md` | 各家實測狀態、踩過的坑與解法 |
| `local/settings.json` | **不進版控**的本機設定（例如 Cloudflare 帳號 ID）；`providers.json` 的網址用 `{名稱}` 引用，缺值的那一家自動停用 |
| `tools/check_secrets.py` | commit 前檢查有沒有像金鑰的字串 |
| `tests/` | 用本機假伺服器測試：回答不被執行、額度用完換下一家、金鑰不外洩、只派給有搜尋的來源 |

測試：`python3 -m unittest discover -s tests -v`

## 路線圖

- **第一階段（現在）**：只回答問題、上網查資料。員工沒有任何檔案或指令權限。
- **之後**：需要員工寫程式、跑指令時，另外用 VM／容器隔離（權限較大，風險也較大，分開管理）。

## 改程式前的審查清單

改 `ask.py` 時，下面每一條都要還成立，並且有測試：
- [ ] 回答沒有被執行、`eval`、`exec`、`subprocess`、當成路徑或網址使用
- [ ] 除了 `--out` 和 `runs/`，沒有寫其他檔案
- [ ] 只連 `providers.json` 的 https 網址
- [ ] 金鑰沒有被寫進檔案、紀錄或印出來
- [ ] `python3 tools/check_secrets.py` 通過

歡迎討論這個結構是否還有更好、更安全的做法。
