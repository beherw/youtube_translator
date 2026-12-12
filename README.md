# 貝爾中文配音工具 2.1.1

貝爾製作

## 直接下載

到 [GitHub Releases](https://github.com/beherw/youtube_translator/releases) 選版本，在 **Assets** 下載對應的執行版：

- **Windows 64 位元** → `Bel-Dub-Windows-v2.1.1.zip`
- **Mac Apple 晶片** → `Bel-Dub-Mac-v2.1.1.zip`

GitHub 會存放並提供這兩個 ZIP。此 repo 目前是私人，請先登入有權限的 GitHub 帳號。GitHub 顯示的 `Source code (zip)` 是程式原始碼，下載可執行版請選上面列出的檔名。

## 開啟工具

解壓縮整個發行 ZIP。Mac 雙擊「貝爾中文配音工具.app」，Windows 雙擊「Start.cmd」。介面會在預設瀏覽器開啟。Python、FFmpeg、YouTube 下載工具和 Whisper 模型都已包含。

- Mac 適用 Apple 晶片（macOS 13 以上）。如果系統阻擋首次開啟，請確認檔案來源，再到「系統設定 → 隱私權與安全性」允許開啟。
- Windows 適用 64 位元 Windows 10／11。開啟時會出現一個終端機視窗，處理影片期間請保持開啟。
- 下載 YouTube 和使用 Edge 台灣女聲需要連網。轉錄和影片合成在本機進行。

## 從影片到繁中配音

1. 貼上 YouTube 網址並載入。選原語，確認下方顯示將使用的 YouTube 音軌，再設定畫質與起訖時間。畫質預設最高 720p，可改選 360p、480p 或 1080p。下載與成品均使用選到的畫質。點「下載選段並轉錄」。進度列會顯示目前階段。有足夠進度資料時會顯示估計剩餘時間。
2. 在「AI 翻譯」選 **本機 Codex** 或 **網頁版 ChatGPT**。本機 Codex 會依提示詞讀寫該專案的檔案。用網頁版時，下載原語 SRT，上傳給 ChatGPT 並貼上提示詞。下載它回傳的繁中 SRT，再點「匯入繁中 SRT」。
3. 確認看到「已讀取這個專案的繁中 SRT」後，點 **輸出 MP4 與 SRT**。工具會檢查字幕、生成配音、處理小幅超時並合成影片。無法安全微調的句子會列出時間點和實際秒數。可自己縮句，或點「複製修正提示詞」請 AI 只改報錯句，再重新輸出。未改動句子會沿用配音快取。
4. 下載 **中文 MP4** 和 **繁中 SRT**。要上傳 YouTube 時，先在 YouTube 工作室上傳 MP4。只想自己看，將瀏覽權限設為「私人」。需要播放器可切換的繁中字幕，再到影片的「字幕」上傳 SRT，選「含時間資訊」。

## 管理專案

每次完成新的影片選段與轉錄，工具都會在 **Documents／中文配音工作室** 建立獨立資料夾。按「新專案」回到網址欄，之前的原語字幕、繁中字幕、音檔快取和成品都保留。按「專案紀錄」可繼續處理舊案。Codex 存檔到提示詞指定位置後，介面會自動讀到。

## 翻譯品質

提示詞要求 AI 先用影片標題和原文查證術語，再按字幕時長估算讀音，最後交付 SRT。名詞唸法、數字、原作者站位與分工要優先保留。查不到的名詞可保留日文或英文，另列待確認項目。長影片可以分批翻，沿用同一份詞表。字幕時間從所選片段的 00:00 起算。

## 影片語言不符時

YouTube 同一支影片可能有多條配音。2.1 會優先下載符合所選原語的音軌，並用同一個語言轉錄。未標示語言的音軌會先檢查所選片段的開頭。舊專案已產出的原語 SRT 會保留。若要重做，開「新專案」，載入同一網址，選回時間範圍和原語後重新轉錄。

## Windows 啟動修復

Windows 2.1.1 會從工具包載入 Python 標準函式庫。請用「全部解壓縮」，在解壓後的 Bel-Dub 資料夾雙擊 Start.cmd。如果資料夾由 OneDrive 同步，請確保整個資料夾已下載到本機。若仍報檔案缺少，先解壓到非同步的本機資料夾，例如 C:\Tools。

## 從其他電腦打包

在 repo 上方選 **Actions → Build portable ZIPs → Run workflow**，選平台並開始執行。有寫入權限的帳號可以觸發打包。跑完後在該次執行頁面的 **Artifacts** 下載 `Bel-Dub-portable`，解壓後就能拿到對應平台的 ZIP。這個檔案保留 7 天，正式版本可從 Releases 取用。

## 在本機打包

`app/` 是本機服務、配音程式和瀏覽器介面。發給使用者的 ZIP 內含執行檔、Python 套件和 Whisper 模型。打包可在 Apple 晶片 Mac 執行，開發機需有 `uv`、Xcode Command Line Tools、`curl`、`bsdtar` 和 `ditto`。

```sh
uv run --no-project --python 3.12 python packaging/build.py all
```

也可指定 `mac` 或 `windows` 只打包一個平台。ZIP 輸出到 `dist/`，下載過的原件會留在 `build/cache/`。Windows 可在解壓後從命令提示字元執行 `Start.cmd --check`，檢查內附 Python、SSL 與主要套件能否載入。

專案的媒體、字幕和語音快取在工具工作資料夾管理。第三方元件與來源見 [THIRD-PARTY.txt](packaging/THIRD-PARTY.txt)。


## 發佈新版 Release

更新 `packaging/build.py` 的版本後提交，再打包兩個平台。到 [Releases](https://github.com/beherw/youtube_translator/releases) 點 **Draft a new release**，建立對應的 `v版本號` 標籤，選擇這次打包用的提交。把兩份 `Bel-Dub-*.zip` 加到 Assets，再點 **Publish release**。版本標籤、原始碼和 ZIP 會留在同一個 Release，平常分享 Release 網址即可。
