# 貝爾中文配音工具

貝爾製作

## 直接下載

到 [GitHub Releases](https://github.com/beherw/youtube_translator/releases) 選版本，在 **Assets** 下載對應的執行版：

- **Windows 64 位元** → `Bel-Dub-Windows-*.zip`
- **Mac Apple 晶片** → `Bel-Dub-Mac-*.zip`

GitHub 會存放並提供這兩個 ZIP。此 repo 目前是私人，請先登入有權限的 GitHub 帳號。GitHub 顯示的 `Source code (zip)` 是程式原始碼，下載可執行版請選上面列出的檔名。

## 開啟工具

解壓縮整個發行 ZIP。Mac 雙擊「貝爾中文配音工具.app」，Windows 雙擊「Start.cmd」。介面會在預設瀏覽器開啟。Python、FFmpeg、YouTube 下載工具和 Whisper 模型都已包含。

- Mac 適用 Apple 晶片（macOS 13 以上）。如果系統阻擋首次開啟，請確認檔案來源，再到「系統設定 → 隱私權與安全性」允許開啟。
- Windows 適用 64 位元 Windows 10／11。開啟時會出現一個終端機視窗，處理影片期間請保持開啟。
- 下載 YouTube 和使用 Edge 台灣女聲需要連網。轉錄和影片合成在本機進行。

分頁不見時，再雙擊原本的啟動檔即可回到同一個作業。Mac 也可點 Dock 的配音工具圖示。所有分頁關閉後，沒有作業或檔案下載時，工具約三分鐘後自動退出。轉錄或配音會繼續跑完。若要立即結束，請使用瀏覽器介面的「結束程式」。

## 從影片到繁中配音

1. 貼上 YouTube 網址並載入。選原語，確認下方顯示將使用的 YouTube 音軌，再設定畫質與起訖時間。畫質預設最高 720p，可改選 360p、480p 或 1080p。下載與成品均使用選到的畫質。點「下載選段並轉錄」。進度列會顯示目前階段。有足夠進度資料時會顯示估計剩餘時間。
2. 在「AI 翻譯」選 **本機 Codex（推薦）** 或 **網頁版 ChatGPT**。本機 Codex 可依提示詞直接讀寫專案字幕。用網頁版時，下載原語字幕檔（.srt），連同提示詞交給 ChatGPT，再匯入它回傳的繁中字幕檔。網頁版通常需要比較多輪校對。
3. 點 **輸出 MP4 與 SRT**。依序生成語音、實測配音時長、合成影片。工具會縮短同一句中不必要的空白。小幅超時時會讓畫面多停一下，並同步順延後面的畫面、語音和字幕，每句最多延長約 0.8 秒。如果有超時句，本機 Codex 可以直接修字幕。用網頁版時，複製修正提示詞，請網頁版 AI 對每句提供自然短版和更短的備用句。將回傳的 JSON 修正方案貼上或上傳，再點「重新嘗試輸出 MP4 與 SRT」。工具會逐句試念，採用實測放得下的短版，並保留原字幕檔。校驗頁也接受完整的 .srt 修正版。
4. 下載 **中文 MP4** 和 **繁中 SRT**。要上傳 YouTube 時，先在 YouTube 工作室上傳 MP4。只想自己看，將瀏覽權限設為「私人」。需要播放器可切換的繁中字幕，再到影片的「字幕」上傳 SRT，選「含時間資訊」。

## 管理專案

每次完成新的影片選段與轉錄，工具都會在 **Documents／中文配音工作室** 建立獨立資料夾。按「新專案」回到網址欄，之前的原語字幕、繁中字幕、音檔快取和成品都保留。按「專案紀錄」可繼續處理舊案。Codex 存檔到提示詞指定位置後，介面會自動讀到。

## 翻譯品質

提示詞要求 AI 先用影片標題和原文查證術語，再按字幕時長估算讀音，最後交付 SRT。名詞唸法、數字、原作者站位與分工要優先保留。查不到的名詞可保留日文或英文，另列待確認項目。長影片可以分批翻，沿用同一份詞表。字幕時間從所選片段的 00:00 起算。

## 影片語言不符時

YouTube 同一支影片可能有多條配音。2.1 會優先下載符合所選原語的音軌，並用同一個語言轉錄。未標示語言的音軌會先檢查所選片段的開頭。舊專案已產出的原語 SRT 會保留。若要重做，開「新專案」，載入同一網址，選回時間範圍和原語後重新轉錄。

## Windows 啟動修復

Windows 2.1.1 起會從工具包載入 Python 標準函式庫。請用「全部解壓縮」，在解壓後的 Bel-Dub 資料夾雙擊 Start.cmd。如果資料夾由 OneDrive 同步，請確保整個資料夾已下載到本機。若仍報檔案缺少，先解壓到非同步的本機資料夾，例如 C:\Tools。

## 從其他電腦打包

在 repo 上方選 **Actions → Build portable ZIPs → Run workflow**，選平台並開始執行。有寫入權限的帳號可以觸發打包。跑完後在該次執行頁面的 **Artifacts** 下載 `Bel-Dub-portable`，解壓後就能拿到對應平台的 ZIP。這個檔案保留 7 天，正式版本可從 Releases 取用。

## 在本機打包

`app/` 是本機服務、配音程式和瀏覽器介面。發給使用者的 ZIP 內含執行檔、Python 套件和 Whisper 模型。打包可在 Apple 晶片 Mac 執行，開發機需有 `uv`、Xcode Command Line Tools、`curl`、`bsdtar` 和 `ditto`。

```sh
uv run --no-project --python 3.12 python packaging/build.py all
```

也可指定 `mac` 或 `windows` 只打包一個平台。ZIP 輸出到 `dist/`，下載過的原件會留在 `build/cache/`。Windows 可在解壓後從命令提示字元執行 `Start.cmd --check`，檢查內附 Python、SSL 與主要套件能否載入。

專案的媒體、字幕和語音快取在工具工作資料夾管理。第三方元件與來源見 [THIRD-PARTY.txt](packaging/THIRD-PARTY.txt)。


## 自動發佈新版

每次推送 `main`，GitHub Actions 都會打包 Mac 和 Windows，成功後發佈新的 Release。標籤以 `VERSION` 和該次工作流程的編號組成，例如 `v2.1.2-build.2`。同一次工作流程重跑時沿用同一個標籤。最近一次成功的版本可從 [最新 Release](https://github.com/beherw/youtube_translator/releases/latest) 取用。
