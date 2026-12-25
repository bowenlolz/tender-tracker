# 標案追蹤

**線上使用：<https://bowenlolz.github.io/tender-tracker/>**（手機可用 Safari「分享 → 加入主畫面」或 Chrome「加到主畫面」）

追蹤政府電子採購網標案的單機網頁。資料來源：g0v／歐噴 [pcc-api](https://pcc-api.openfun.app/)，收集自政府電子採購網。個人、非營利使用；正式投標請以政府電子採購網公告為準。

登入帳號（Email＋密碼，由管理者建立）後，追蹤清單、公司設定、歷史標案、推薦結果與歐噴 token 會在所有裝置自動同步；未登入時資料存在各裝置瀏覽器，可用 QR Code 或同步連結搬移。

建議到 [data.openfun.tw/user](https://data.openfun.tw/user) 申請長期 token 貼到「設定」，可避免訪客限流（同一個網路查詢太頻繁會被暫時擋下）。


## 搜尋及自動更新

- 搜尋可依公告類型、期間、預算及截標期限篩選；篩選只涵蓋已載入的公告，必要時請載入更多。
- 最近一次成功的搜尋首頁有本機快取，遇到 API 失敗可用相同查詢讀取，結果會標示快取時間。
- 網頁在前景開啟且連線時，每 60 分鐘自動檢查追蹤項目；被資料來源限流時會暫停查詢、逐步拉長間隔（2／5／15／30 分鐘），失敗保留舊資料及未完成的更新進度。
- 設定中的系統通知需由使用者自行授權，支援新動態與三天內截標提醒；不是背景推播，關閉網頁後不會定時查詢。

## 報價參考與可能對手

打開任一件標案的詳細資料，按「💡 報價參考與可能對手 → 開始分析」：

- 讀取同機關近 3 年的決標公告，找出案名或預算相近的類似案件
- 顯示類似案件的決標比（決標金額÷預算金額）中位數與常見區間，並依本案預算推估決標金額範圍
- 列出常來這個機關投標的廠商：類似案與近 3 年的投標／得標次數、得標時的平均決標比，我們公司會標示出來
- 同一機關的分析結果在這台裝置保留 24 小時，再開其他同機關案件不用重新下載

## 自動測試

每次送 PR 或更新 `main`，GitHub Actions 會用模擬資料跑 `tests/run_tests.py`（不連外部 API、不用 token），有任何一項失敗就會標紅。合併 PR 前請先確認測試是綠勾。

本機執行：

```
pip install playwright && python -m playwright install chromium
python tests/run_tests.py
```

## 公司共用清單

全公司共用同一份追蹤標案、歷史標案、觀察廠商與公司設定；主題、token、推薦設定仍是每個人自己的。

- 權限：**管理者**（建立清單、加人、改權限、解散）、**可編輯**、**只能檢視**
- 每件標案會記錄最後是誰、什麼時候修改（卡片上的「✎ 王小明・12/23 10:20」）
- 兩個人同時修改不同標案，或同一件的不同欄位，會自動合併，不會互相蓋掉
- 加入時可以選擇把自己原本的清單併進公司清單；不併入的話會先在個人帳號另存備份
- 被移除或清單解散時，裝置上會保留一份當時清單的副本

### 使用步驟（管理者）

1. Firebase 主控台 → Firestore Database → 規則，換成下面的規則並「發布」
2. Firebase 主控台 → Authentication：
   - 「登入方式」→ 電子郵件/密碼 → 開啟「電子郵件連結（無密碼登入）」
   - 「設定」→ 使用者動作 → 勾選「啟用建立（註冊）」
   - 「設定」→ 授權網域 → 確認有 `bowenlolz.github.io`
3. 網站「設定 → 公司共用清單」→ 建立，再輸入同事的 Email、名稱和權限
4. 同事打開網站「設定 → 帳號登入」，輸入同一個 Email → 寄登入連結到信箱 → 點信裡的連結，登入後會跳出加入邀請（不用另外建帳號）

開放建立帳號後，任何人都能用自己的 Email 登入成個人帳號，但只看得到自己的資料；只有被加進公司清單的 Email 才看得到公司資料。

### Firestore 規則

```
rules_version = '2';
service cloud.firestore {
  match /databases/{database}/documents {
    // 個人帳號：只有本人能讀寫
    match /users/{uid} {
      allow read, delete: if request.auth != null && request.auth.uid == uid;
      allow create, update: if request.auth != null && request.auth.uid == uid
        && (!('data' in request.resource.data) || (request.resource.data.data is string && request.resource.data.data.size() < 500000));
    }
    // 公司共用清單：成員才能讀；管理者管成員；可編輯的人只能改清單內容
    match /teams/{teamId} {
      function me() { return request.auth.token.email.lower(); }
      function roleIn(d) { return d.roles.get(me(), ''); }
      allow read: if request.auth != null && me() in resource.data.memberEmails;
      allow create: if request.auth != null
        && request.resource.data.owner == request.auth.uid
        && roleIn(request.resource.data) == 'owner'
        && me() in request.resource.data.memberEmails
        && request.resource.data.data is string && request.resource.data.data.size() < 900000;
      allow update: if request.auth != null
        && request.resource.data.data is string && request.resource.data.data.size() < 900000
        && ((roleIn(resource.data) == 'owner' && roleIn(request.resource.data) == 'owner' && request.resource.data.owner == resource.data.owner)
          || (roleIn(resource.data) == 'editor' && request.resource.data.diff(resource.data).affectedKeys().hasOnly(['data', 'updated', 'updatedBy'])));
      allow delete: if request.auth != null && roleIn(resource.data) == 'owner';
    }
    // 唯讀分享連結：知道代號就能讀，但不能列出全部；只有建立的人或公司清單的管理者、可編輯成員能更新
    match /shares/{shareId} {
      function me2() { return request.auth.token.email.lower(); }
      function teamRole(t) { return get(/databases/$(database)/documents/teams/$(t)).data.roles.get(me2(), ''); }
      allow get: if true;
      allow list: if false;
      allow create: if request.auth != null
        && request.resource.data.uid == request.auth.uid
        && request.resource.data.data is string && request.resource.data.data.size() < 900000
        && (request.resource.data.team == '' || teamRole(request.resource.data.team) in ['owner', 'editor']);
      allow update: if request.auth != null
        && request.resource.data.data is string && request.resource.data.data.size() < 900000
        && request.resource.data.uid == resource.data.uid && request.resource.data.team == resource.data.team
        && (resource.data.uid == request.auth.uid || (resource.data.team != '' && teamRole(resource.data.team) in ['owner', 'editor']));
      allow delete: if request.auth != null
        && (resource.data.uid == request.auth.uid || (resource.data.team != '' && teamRole(resource.data.team) == 'owner'));
    }
  }
}
```


## 唯讀分享連結

「設定 → 唯讀分享連結」可以產生一個 `share.html#代號` 的網址，傳給老闆或主管，對方不用登入就能看追蹤中的標案（階段、截標、開標、預算、決標）。

- 可選擇是否包含備註、押標金、歷史標案。
- 清單有變動（自己或共用清單的可編輯成員修改、立即更新）會在幾秒內自動更新分享內容；唯讀頁每 5 分鐘自動重新讀取。
- 拿到連結的人都看得到內容，代號是 16 碼亂數，無法被列出或猜到；「換新連結」會讓舊連結失效，「停止分享」會刪除雲端內容。
- 需要在 Firestore 規則加上上面的 `shares` 區塊。
