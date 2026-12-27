"""標案追蹤 自動測試

用模擬資料跑網站（不會連到 pcc-api.openfun.app，也不會載入 Firebase），
每一項測試失敗都會列出原因，最後有任何失敗就以非 0 結束，讓 GitHub 標紅。

本機執行：
  pip install playwright && python -m playwright install chromium
  python tests/run_tests.py            # 全部
  python tests/run_tests.py price      # 只跑名稱含 price 的測試
可用 CHROME_PATH 指定瀏覽器執行檔。
"""
import asyncio, json, os, socket, subprocess, sys, time, traceback, datetime
from playwright.async_api import async_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ME = ('80230335', '得意營造有限公司')
OT = ('12345678', '某某營造股份有限公司')
OT2 = ('87654321', '乙級營造有限公司')
H = {'Access-Control-Allow-Origin': '*'}
TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


# ---------- 模擬資料 ----------
def award_recs(j, bidders, budget=5000000, award=4000000, unit='1.1', title=None):
    title = title or f'{j} 管線工程'
    d = {'決標資料:總決標金額': f'{award:,}元', '採購資料:預算金額': f'{budget:,}元'}
    for i, (bid, name, won) in enumerate(bidders, 1):
        d[f'投標廠商:投標廠商{i}:廠商代碼'] = bid
        d[f'投標廠商:投標廠商{i}:廠商名稱'] = name
        d[f'投標廠商:投標廠商{i}:是否得標'] = '是' if won else '否'
    return [
        {'date': 20261201, 'filename': j + '1', 'brief': {'type': '公開招標公告', 'title': title}, 'detail': {'採購資料:預算金額': f'{budget:,}元'}, 'unit_id': unit, 'job_number': j},
        {'date': 20261215, 'filename': j + '2', 'brief': {'type': '決標公告', 'title': title, 'companies': brief_award(j, title, budget, award, bidders)['brief']['companies']}, 'detail': d, 'unit_id': unit, 'job_number': j},
    ]


def open_recs(j, unit='1.1', title=None, budget=8000000):
    return [{'date': 20261201, 'filename': j + '1', 'brief': {'type': '公開招標公告', 'title': title or f'{j} 管線工程'},
             'detail': {'採購資料:預算金額': f'{budget:,}元', '機關資料:機關名稱': '測試自來水處'}, 'unit_id': unit, 'job_number': j, 'unit_name': '測試自來水處'}]


def brief_award(j, title, budget, award, bidders, date=20251001):
    """listbyunit 回傳的決標公告摘要（只有 brief，不含詳細欄位）"""
    ids, names, id_key, name_key = [], [], {}, {}
    wi = li = 0
    for i, (bid, name, won) in enumerate(bidders, 1):
        ids.append(bid); names.append(name)
        id_key[bid] = [f'投標廠商:投標廠商{i}:廠商代碼']
        if won:
            wi += 1; role = f'決標品項:第1品項:得標廠商{wi}:得標廠商'
        else:
            li += 1; role = f'決標品項:第1品項:未得標廠商{li}:未得標廠商'
        name_key[name] = [f'投標廠商:投標廠商{i}:廠商名稱', role]
    return {'date': date, 'filename': j + 'A', 'job_number': j, 'unit_id': '1.1', 'unit_name': '測試自來水處', 'award_amount': award, 'budget_amount': budget,
            'brief': {'type': '決標公告', 'title': title, 'companies': {'ids': ids, 'names': names, 'id_key': id_key, 'name_key': name_key}}}


class Mock:
    """模擬 pcc-api。mode: ok / limited（429 沒有 CORS 標頭）/ down"""

    def __init__(self, tenders=None, unit_awards=None):
        self.mode = 'ok'; self.calls = []; self.tenders = tenders or {}; self.unit_awards = unit_awards or []; self.company_recs = []

    async def handle(self, route):
        r = route.request; u = r.url
        self.calls.append(u.split('/api/')[1] if '/api/' in u else u)
        if self.mode == 'limited':
            if 'ping=' in u:
                return await route.fulfill(status=429, body='x')
            return await route.abort()
        if self.mode == 'down':
            return await route.abort()
        cols = u.count('columns')
        if cols > 3 and 'authorization' not in r.headers:
            return await route.fulfill(status=400, headers=H, content_type='application/json', body='{"message":"columns[] 最多只能指定 3 個欄位"}')
        if '/api/getinfo' in u:
            return await self.json(route, {'最新資料時間': '2026-12-18T00:00:00+08:00'})
        if '/api/tender' in u:
            j = u.split('job_number=')[1].split('&')[0]
            return await self.json(route, {'records': self.tenders.get(j, []), 'unit_name': '測試自來水處'})
        if '/api/listbyunit' in u:
            return await self.json(route, {'page': 1, 'limit': 1000, 'total': len(self.unit_awards), 'total_page': 1, 'records': self.unit_awards})
        if '/api/searchbycompany' in u and self.company_recs:
            return await self.json(route, {'records': self.company_recs, 'total_records': len(self.company_recs), 'total_pages': 1})
        return await self.json(route, {'records': [], 'total_records': 0})

    async def json(self, route, obj):
        await route.fulfill(status=200, headers=H, content_type='application/json', body=json.dumps(obj))


class Ctx:
    def __init__(self, browser, base, mock):
        self.browser, self.base, self.mock = browser, base, mock
        self.errors = []; self.external = []

    async def __aenter__(self):
        self.c = await self.browser.new_context(viewport={'width': 1100, 'height': 900}, service_workers='block')
        await self.c.route('**/pcc-api.openfun.app/**', self.mock.handle)

        async def ext(route):
            self.external.append(route.request.url); await route.abort()
        await self.c.route('https://www.gstatic.com/**', ext)
        await self.c.route('**/firestore.googleapis.com/**', ext)
        await self.c.route('**/identitytoolkit.googleapis.com/**', ext)
        self.p = await self.c.new_page()
        self.p.on('pageerror', lambda e: self.errors.append(str(e)))
        return self

    async def __aexit__(self, *a):
        await self.c.close()

    async def start(self, seed=None):
        p = self.p
        await p.goto(self.base + '/index.html')
        if seed is not None:
            await p.evaluate("s=>{localStorage.clear(); localStorage.setItem('pcc_standalone_v1', s)}", json.dumps(seed))
            await p.reload()
        await p.wait_for_function('typeof S==="object" && typeof render==="function"')
        return p

    async def refresh(self, full=True):
        await self.p.evaluate(f'refresh({{full:{str(full).lower()}}})')
        await self.p.wait_for_function('!busy', timeout=60000)

    def no_errors(self):
        check(not self.errors, '頁面錯誤：' + ' | '.join(self.errors[:3]))


def base_seed(**k):
    # lastCheck 設為現在，避免開頁就自動更新、讓測試結果跟執行時間有關
    s = {'archInit': 1, 'lastCheck': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'vendors': [], 'company': {'id': ME[0], 'name': ME[1]}, 'tenders': []}
    s.update(k); return s


def tracked(j, stage='', archived=None, status='公開招標公告'):
    return {'unit_id': '1.1', 'job_number': j, 'title': f'{j} 管線工程', 'stage': stage, 'archived': archived, 'archiveReason': '手動' if archived else None,
            'seen': [j + '1'], 'last': {'status': status, 'timeline': [{'date': 20261201, 'type': status}], 'winners': []}}


# ---------- 測試 ----------
@test
async def smoke_load_and_tabs(ctx):
    p = await ctx.start(base_seed())
    for tab in ['tenders', 'vendors', 'search', 'backup', 'events']:
        await p.click(f'nav [data-tab={tab}]')
        check(await p.evaluate(f"document.querySelector('nav [data-tab={tab}]').classList.contains('on')"), f'{tab} 分頁無法切換')
    check(await p.evaluate('typeof APP_VER') == 'string', '找不到 APP_VER')
    ctx.no_errors()


@test
async def no_firebase_without_login(ctx):
    await ctx.start(base_seed())
    await ctx.p.wait_for_timeout(1500)
    check(not [u for u in ctx.external if 'gstatic' in u or 'googleapis' in u], '未登入卻載入了 Firebase：' + str(ctx.external[:2]))
    ctx.no_errors()


@test
async def refresh_updates_status(ctx):
    ctx.mock.tenders = {'A': award_recs('A', [(OT[0], OT[1], True)])}
    p = await ctx.start(base_seed(tenders=[tracked('A', 'prep')], autoArchive={'award': False, 'drop': False}))
    await ctx.refresh()
    st = await p.evaluate('S.tenders[0].last.status')
    check(st == '決標公告', f'更新後狀態應為決標公告，實際：{st}')
    check(await p.evaluate('S.tenders[0].last.winners.join()') == OT[1], '得標廠商沒有更新')
    ctx.no_errors()


@test
async def auto_outcome_by_bidders(ctx):
    ctx.mock.tenders = {
        'A': award_recs('A', [(ME[0], ME[1], True), (OT[0], OT[1], False)]),
        'B': award_recs('B', [(ME[0], ME[1], False), (OT[0], OT[1], True)]),
        'C': award_recs('C', [(OT[0], OT[1], True)]),
        'D': award_recs('D', [(OT[0], OT[1], True)]),
    }
    arch = '2026-12-10T00:00:00Z'
    p = await ctx.start(base_seed(tenders=[tracked('A', 'bid', arch), tracked('B', 'bid', arch), tracked('C', '', arch), tracked('D', 'eval')]))
    await ctx.refresh()
    got = await p.evaluate("Object.fromEntries(S.tenders.map(t=>[t.job_number, [!!t.archived, outcomeOf(t).k||outcomeOf(t).label]]))")
    check(got['A'][1] in ('won', '已得標'), f'A 應判斷為已得標：{got["A"]}')
    check(got['B'][1] in ('lost', '未得標'), f'B 應判斷為未得標：{got["B"]}')
    check(got['C'][1] in ('nobid', '未投標'), f'C 應判斷為未投標：{got["C"]}')
    check(got['D'][0], 'D 決標後應自動移入歷史標案')
    ctx.no_errors()


@test
async def manual_archive_with_result(ctx):
    p = await ctx.start(base_seed(tenders=[tracked('A', 'prep'), tracked('B', 'prep')]))
    await p.click('nav [data-tab=tenders]')
    await p.locator('#tenders details.more:not(.exp) summary').first.click()
    await p.locator('#tenders details.more[open] [data-arch]').click()
    await p.click('.pick [data-r=nobid]')
    await p.wait_for_timeout(200)
    t = await p.evaluate("S.tenders.find(t=>t.job_number==='A')")
    check(t.get('archived') and t.get('result') == 'nobid', f'手動移入歷史並選未投標失敗：{t.get("archived")}, {t.get("result")}')
    await p.click('#t-view [data-tv=history]')
    check(await p.locator('#hist-list .card').count() == 1, '歷史標案清單應有 1 件')
    await p.locator('#hist-list [data-unarch]').first.click(); await p.wait_for_timeout(200)
    check(not await p.evaluate("S.tenders.find(t=>t.job_number==='A').archived"), '移回追蹤失敗')
    ctx.no_errors()


@test
async def auto_archive_setting_in_settings(ctx):
    p = await ctx.start(base_seed())
    await p.click('nav [data-tab=backup]')
    await p.evaluate("document.getElementById('arch-card')?.classList.remove('shut')")
    check(await p.locator('#aa-award').count() == 1, '設定裡找不到「決標後自動移入歷史」選項')
    await p.uncheck('#aa-award'); await p.wait_for_timeout(100)
    check(await p.evaluate('S.autoArchive && S.autoArchive.award') is False, '取消勾選後 S.autoArchive.award 應為 false')
    ctx.no_errors()


@test
async def rate_limit_backoff_and_recover(ctx):
    ctx.mock.mode = 'limited'
    p = await ctx.start(base_seed(tenders=[tracked('A')], lastCheck=datetime.datetime.now(datetime.timezone.utc).isoformat()))
    await p.wait_for_function('S.fresh && (S.fresh.latest||S.fresh.error)', timeout=60000)
    check(await p.evaluate('!!S.apiLimit'), '429 時應進入限流等待')
    check('限流' in (await p.text_content('#fresh') or ''), '橫幅應顯示限流')
    ctx.mock.mode = 'ok'; ctx.mock.tenders = {'A': open_recs('A')}
    await p.click('#fresh-retry'); await p.wait_for_timeout(1500)
    check(not await p.evaluate('!!S.apiLimit'), '恢復後應清除限流狀態')
    ctx.no_errors()


@test
async def guest_columns_are_chunked(ctx):
    p = await ctx.start(base_seed())
    ctx.mock.calls.clear()
    r = await p.evaluate("api('/api/searchbytitle',{query:'x',page:1,'columns[]':['a','b','c','d','e']}).then(()=>'ok').catch(e=>'ERR '+e.message)")
    check(r == 'ok', f'5 個欄位應自動拆成多次查詢：{r}')
    check(all(c.count('columns') <= 3 for c in ctx.mock.calls if 'searchbytitle' in c), '每次查詢欄位數應 ≤ 3')
    ctx.no_errors()


@test
async def export_import_roundtrip(ctx):
    p = await ctx.start(base_seed(tenders=[tracked('A', 'bid', '2026-12-10T00:00:00Z')]))
    await p.evaluate("S.tenders[0].result='lost'; S.tenders[0].note='押標金 10 萬'")
    data = await p.evaluate('exportData()')
    await p.evaluate("d=>{ S.tenders=[]; applyData(JSON.parse(d), true); }", data)
    t = await p.evaluate('S.tenders[0]')
    check(t['job_number'] == 'A' and t.get('archived') and t.get('result') == 'lost' and t.get('note') == '押標金 10 萬', f'匯出再匯入後資料不一致：{t}')
    ctx.no_errors()


@test
async def award_bidders_parser(ctx):
    p = await ctx.start(base_seed())
    rec = brief_award('X', '測試', 100, 90, [(OT[0], OT[1], True), (ME[0], ME[1], False)])
    got = await p.evaluate('r=>awardBidders(r)', rec)
    check(len(got) == 2, f'應解析出 2 家投標廠商：{got}')
    win = [b for b in got if b['won']]
    check(len(win) == 1 and win[0]['id'] == OT[0], f'得標廠商解析錯誤：{got}')
    check(any(b['id'] == ME[0] and not b['won'] for b in got), '未得標廠商（統編）解析錯誤')
    ctx.no_errors()


@test
async def price_reference_and_rivals(ctx):
    awards = [
        brief_award('P1', '115年度彰化地區送水管線汰換工程', 10000000, 8500000, [(OT[0], OT[1], True), (ME[0], ME[1], False), (OT2[0], OT2[1], False)], 20260301),
        brief_award('P2', '114年度彰化地區送水管線汰換工程', 9000000, 8100000, [(OT[0], OT[1], True), (OT2[0], OT2[1], False)], 20250601),
        brief_award('P3', '員林地區配水管線汰換工程', 12000000, 9600000, [(OT2[0], OT2[1], True), (OT[0], OT[1], False)], 20251101),
        brief_award('P4', '彰化地區送水管線汰換工程(第二期)', 11000000, 9900000, [(ME[0], ME[1], True), (OT[0], OT[1], False)], 20260801),
        brief_award('P5', '彰化給水廠清潔勞務', 500000, 480000, [('11111111', '清潔公司', True)], 20260101),
        brief_award('P6', '辦公室影印機租賃', 300000, 290000, [('22222222', '影印公司', True)], 20260201),
    ]
    ctx.mock.unit_awards = awards
    ctx.mock.tenders = {'N': open_recs('N', title='116年度彰化地區送水管線汰換工程', budget=10000000)}
    p = await ctx.start(base_seed())
    await p.evaluate("openTender('1.1','N')")
    await p.wait_for_selector('#pr-run')
    await p.click('#pr-run')
    await p.wait_for_selector('#pr-body .kpi', timeout=20000)
    text = (await p.text_content('#pr-body')).replace('\n', ' ')
    check('4 件' in text, f'類似案件應為 4 件（排除清潔、影印）：{text[:160]}')
    check('決標比中位數' in text and '%' in text, '應顯示決標比中位數')
    check('推估' in text, '未決標的案件應顯示推估決標金額')
    rows = await p.eval_on_selector_all('#pr-body table.bid tr', 'trs=>trs.map(t=>t.textContent.replace(/\\s+/g," "))')
    check(any(OT[1] in r for r in rows[:3]), f'最常投標的 {OT[1]} 應排在前面：{rows[:3]}')
    check(await p.locator('#pr-body tr.me').count() == 1, '應標示我們公司：' + str(rows[:6]) + str(await p.evaluate('JSON.stringify(S.company)')))
    check('清潔公司' not in ' '.join(rows[:6]), '只投過一次、不相關的廠商不應排在對手名單')
    # 第二次開啟同機關案件 → 直接用快取顯示，不再查詢
    n_before = len([c for c in ctx.mock.calls if 'listbyunit' in c])
    await p.evaluate('closeSheet()'); await p.evaluate("openTender('1.1','N')")
    await p.wait_for_selector('#pr-body .kpi', timeout=10000)
    check(len([c for c in ctx.mock.calls if 'listbyunit' in c]) == n_before, '同機關第二次分析應使用快取')
    ctx.no_errors()


@test
async def quick_refresh_skips_rescan(ctx):
    ctx.mock.tenders = {'A': open_recs('A')}
    p = await ctx.start(base_seed(tenders=[tracked('A')]))
    await p.evaluate("S.scanUpTo='20261217'; S.lastFull=new Date().toISOString(); S.scanDone=null")
    ctx.mock.calls.clear(); await ctx.refresh(False)
    first = len([c for c in ctx.mock.calls if 'listbydate' in c])
    ctx.mock.calls.clear(); await ctx.refresh(False)
    second = len([c for c in ctx.mock.calls if 'listbydate' in c])
    check(first >= 1, '第一次快速更新應掃描最新一天的公告')
    check(second == 0, f'6 小時內第二次快速更新不應重複下載整天公告（實際 {second} 次）')
    ctx.no_errors()


XSS = '<img src=x onerror="window.__xss=(window.__xss||0)+1">'


@test
async def xss_in_titles_and_names(ctx):
    comp = brief_award('A', 't', 1, 1, [('1', XSS, True)])['brief']['companies']
    ctx.mock.tenders = {'A': [{'date': 20261201, 'filename': 'A1', 'brief': {'type': '公開招標公告', 'title': 'A' + XSS}, 'detail': {'機關資料:機關名稱': XSS, '其他:履約地點': XSS}, 'unit_id': '1.1', 'job_number': 'A', 'unit_name': XSS},
                              {'date': 20261215, 'filename': 'A2', 'brief': {'type': '決標公告', 'title': 'A' + XSS, 'companies': comp}, 'detail': {'投標廠商:投標廠商1:廠商名稱': XSS, '投標廠商:投標廠商1:廠商代碼': '1', '投標廠商:投標廠商1:是否得標': '是'}, 'unit_id': '1.1', 'job_number': 'A'}]}
    ctx.mock.unit_awards = [brief_award('P%d' % i, 'A' + XSS, 1000, 900, [('9', XSS, True), ('8', '乙' + XSS, False)]) for i in range(6)]
    p = await ctx.start(base_seed(tenders=[dict(tracked('A'), title='T' + XSS, note=XSS)], vendors=[{'id': '1', 'name': XSS, 'note': XSS}],
                                  events=[{'kind': XSS, 'title': XSS, 'unit': XSS, 'headline': XSS, 'date': 20261201, 'u': '1.1', 'j': 'A'}], company={'id': '1', 'name': XSS}))
    await ctx.refresh()
    for tab in ['events', 'tenders', 'vendors', 'backup']:
        await p.click(f'nav [data-tab={tab}]')
    await p.evaluate("openTender('1.1','A')"); await p.wait_for_selector('#pr-run'); await p.click('#pr-run')
    await p.wait_for_selector('#pr-body .kpi', timeout=20000)
    check(await p.evaluate('window.__xss||0') == 0, '標題或廠商名稱中的 HTML 被執行了')
    ctx.no_errors()


@test
async def malformed_api_responses(ctx):
    class M(Mock):
        async def handle(self, route):
            u = route.request.url
            if '/api/getinfo' in u:
                return await self.json(route, {'最新資料時間': '2026-12-18T00:00:00+08:00'})
            if 'job_number=H' in u:
                return await route.fulfill(status=502, headers=H, content_type='text/html', body='<html>Bad gateway</html>')
            if 'job_number=N' in u:
                return await self.json(route, {'records': None})
            if 'job_number=X' in u:
                return await self.json(route, {'records': [{'date': None, 'brief': None, 'detail': None}, {'date': '20261201', 'brief': {'type': None, 'companies': {'name_key': None}}, 'detail': {'決標資料:總決標金額': '不詳'}}]})
            if 'job_number=E' in u:
                return await route.fulfill(status=200, headers=H, content_type='application/json', body='')
            return await super().handle(route)
    ctx.mock = M()
    await ctx.c.unroute('**/pcc-api.openfun.app/**'); await ctx.c.route('**/pcc-api.openfun.app/**', ctx.mock.handle)
    p = await ctx.start(base_seed(tenders=[tracked(j) for j in 'HNXE']))
    await ctx.refresh()
    errs = await p.evaluate("Object.fromEntries(S.tenders.map(t=>[t.job_number, t.error||'']))")
    check('故障' in errs['H'] and '故障' in errs['E'], f'502／空白回應應顯示「資料來源暫時故障」：{errs}')
    for j in 'HNXE':
        await p.evaluate(f"openTender('1.1','{j}')"); await p.wait_for_timeout(300)
    ctx.no_errors()


@test
async def damaged_local_data_is_kept(ctx):
    p = ctx.p
    await p.goto(ctx.base + '/README.md')  # 同網域、但不執行網站程式，避免開頁時把測試資料蓋掉
    await p.evaluate("localStorage.setItem('pcc_standalone_v1','{\"tenders\":[{\"unit_id\":\"1\",\"job_number\":\"A\"}],\"vendors\":[')")
    await p.goto(ctx.base + '/index.html'); await p.wait_for_timeout(500)
    keys = await p.evaluate("Object.keys(localStorage).filter(k=>k.includes('_damaged_'))")
    check(keys, '損壞的本機資料應另外保存，不可直接被覆蓋')
    await p.evaluate("localStorage.setItem('pcc_standalone_v1', JSON.stringify({tenders:null,vendors:{},events:'x',company:null,profiles:null}))")
    await p.reload(); await p.wait_for_timeout(500)
    for tab in ['events', 'tenders', 'vendors', 'backup']:
        await p.click(f'nav [data-tab={tab}]')
    ctx.no_errors()


@test
async def import_rejects_bad_items(ctx):
    p = await ctx.start(base_seed(tenders=[tracked('A')]))
    for v in ['abc', '{"vendors":[],"tenders":"x"}', '{"vendors":[null,{"name":"甲"}],"tenders":[null,1,"s",{"title":"沒有案號"},{"unit_id":"1","job_number":"B"}]}']:
        await p.evaluate("v=>{document.querySelector('#io').value=v}", v)
        await p.evaluate("readIO().then(d=>{ if(d) applyData(d,false); render(); })"); await p.wait_for_timeout(200)
    for tab in ['events', 'tenders', 'vendors']:
        await p.click(f'nav [data-tab={tab}]')
    check(await p.evaluate("S.tenders.map(t=>t.job_number).join()") == 'A,B', '匯入後應只多出有效的 B')
    ctx.no_errors()


@test
async def two_tabs_do_not_overwrite(ctx):
    p = await ctx.start(base_seed(tenders=[tracked('A'), tracked('B'), tracked('C')], lastCheck=datetime.datetime.now(datetime.timezone.utc).isoformat()))
    p2 = await ctx.c.new_page(); await p2.goto(ctx.base + '/index.html'); await p2.wait_for_timeout(300)
    await p2.click('nav [data-tab=tenders]')
    inp = p2.locator('#tenders input[data-note]').first; await inp.click(); await inp.type('分頁2輸入中')
    await p.evaluate("S.tenders=S.tenders.filter(t=>t.job_number!=='C'); S.tenders.push({unit_id:'1.1',job_number:'D',title:'D'}); S.tenders.find(t=>t.job_number==='B').stage='eval'; save()")
    await p2.click('nav [data-tab=vendors]'); await p2.wait_for_timeout(200)
    saved = await p2.evaluate("JSON.parse(localStorage.getItem('pcc_standalone_v1')).tenders.map(t=>t.job_number+':'+(t.stage||'')+':'+(t.note||'')).join(' ')")
    check(saved == 'A::分頁2輸入中 B:eval: D::', f'兩個分頁的修改應合併：{saved}')
    await p2.evaluate("S.tenders[0].stage='bid'; save()"); await p.wait_for_timeout(300)
    live = await p.evaluate("S.tenders.map(t=>t.job_number+':'+(t.stage||'')).join(' ')")
    check(live == 'A:bid B:eval D:', f'另一個分頁的修改應自動同步到畫面：{live}')
    ctx.no_errors()


@test
async def narrow_phone_no_horizontal_scroll(ctx):
    ctx.mock.tenders = {'A': award_recs('A', [(OT[0], OT[1] + '台中分公司' * 3, True), (ME[0], ME[1], False)], title='很長的標案名稱' * 12)}
    ctx.mock.unit_awards = [brief_award('P%d' % i, '管線工程' + '很長' * 30, 1000, 900, [('9', '超長廠商名稱股份有限公司' * 3, True)]) for i in range(6)]
    await ctx.p.set_viewport_size({'width': 320, 'height': 700})
    p = await ctx.start(base_seed(tenders=[dict(tracked('A'), title='很長的標案名稱' * 12, note='備註' * 40), dict(tracked('B', 'bid', '2026-12-10T00:00:00Z'), title='X' * 120)], vendors=[{'id': '1', 'name': '很長的廠商名稱' * 8}]))
    await ctx.refresh()
    bad = []
    for tab in ['events', 'tenders', 'vendors', 'search', 'backup']:
        await p.click(f'nav [data-tab={tab}]'); await p.wait_for_timeout(100)
        ov = await p.evaluate('document.documentElement.scrollWidth-innerWidth')
        if ov > 1:
            bad.append(f'{tab} {ov}px')
    await p.evaluate("openTender('1.1','A')"); await p.wait_for_selector('#pr-run'); await p.click('#pr-run'); await p.wait_for_selector('#pr-body .kpi', timeout=20000)
    ov = await p.evaluate("Math.max(document.documentElement.scrollWidth-innerWidth, (s=>s.scrollWidth-s.clientWidth)(document.getElementById('sh-body')))")
    if ov > 1:
        bad.append(f'詳細資料 {ov}px')
    check(not bad, '320px 寬手機出現橫向捲動：' + '、'.join(bad))
    ctx.no_errors()


@test
async def accent_theme_switch(ctx):
    p = await ctx.start(base_seed())
    await p.click('nav [data-tab=backup]')
    if await p.evaluate("document.getElementById('pref-card').classList.contains('shut')"):
        await p.click('#pref-card > .t')
    for ac in ['orange', 'navy', 'warm', 'graphite', 'forest', 'wine', 'contrast', 'soft', 'teal']:
        await p.click(f'#accent-seg [data-ac={ac}]')
        check(await p.evaluate('document.documentElement.dataset.accent') == ac, f'主題色沒有切換成 {ac}')
    await p.click('#accent-seg [data-ac=orange]'); await p.reload(); await p.wait_for_timeout(300)
    check(await p.evaluate('document.documentElement.dataset.accent') == 'orange', '重新整理後主題色應保留')
    ctx.no_errors()


@test
async def export_progress_layout(ctx):
    d = {'機關資料:機關名稱': '台灣中油股份有限公司', '機關資料:單位名稱': '採購處', '採購資料:採購金額級距': '巨額', '採購資料:預算金額': '345,625,007元',
         '招標資料:招標方式': '公開招標', '招標資料:決標方式': '最低標', '招標資料:招標狀態': '第一次公開招標', '招標資料:公告日': '115/08/07',
         '領投開標:截止投標': '115/09/10 17:00', '領投開標:開標時間': '115/09/11 10:00', '領投開標:開標地點': '505開標室',
         '領投開標:是否須繳納押標金:押標金額度': '136萬9000元整', '領投開標:收受投標文件地點': 'B1外收發室', '其他:履約期限': '410工作天',
         '其他:契約是否訂有依物價指數調整價金規定': '是', '其他:廠商資格摘要': '1.登記證明\n2.納稅證明', '其他:是否訂有與履約能力有關之特定資格': '是',
         '其他:是否訂有與履約能力有關之特定資格:實績': '單次契約金額不低於1億元'}
    ctx.mock.tenders = {'A': [{'date': 20260807, 'filename': 'A1', 'brief': {'type': '公開招標公告', 'title': '配氣站埋管工程'}, 'detail': d, 'unit_id': '1.1', 'job_number': 'A'}]}
    p = await ctx.start(base_seed(tenders=[tracked('A', 'prep')]))
    rows = await p.evaluate("fillInfo(sortedActive()).then(()=>progressTable(sortedActive()))")
    got = {r[0]: r[1] for r in rows}
    check(got['標案案號'] == 'A' and got['預算金額'] == 345625007 and got['押標金'] == 1369000, f'金額欄位錯誤：{got["預算金額"]} {got["押標金"]}')
    check(got['開標地點'] == '505開標室' and got['履約期限'] == '410工作天' and got['決標方式'] == '最低標', '詳細欄位沒有帶出來')
    check(got['特定資格'] == '單次契約金額不低於1億元', f'特定資格應只留內容：{got["特定資格"]!r}')
    check([r[0] for r in rows][:3] == ['標案案號', '標案名稱', '機關名稱'], '列順序應與標案進度格式相同')
    size = await p.evaluate("xlsxBlob(progressTable(sortedActive()),'標案進度').size")
    check(size > 1000, 'Excel 檔產生失敗')
    ctx.no_errors()


@test
async def team_shared_list(ctx):
    """公司共用清單：建立、加入成員、合併、同步、同時修改、只能檢視、移除、解散（用假的 Firebase）"""
    from fake_firebase import FakeFirebase
    fb = FakeFirebase({'a@dy.tw': ('pw123456', 'uA'), 'b@dy.tw': ('pw123456', 'uB'), 'c@dy.tw': ('pw123456', 'uC')})
    pages, errs = {}, []

    async def login(email, tenders):
        c = await ctx.browser.new_context(viewport={'width': 1000, 'height': 900}, service_workers='block')
        await fb.setup(c); await c.route('**/pcc-api.openfun.app/**', ctx.mock.handle)
        p = await c.new_page(); p.on('pageerror', lambda e: errs.append(f'{email}: {e}'))
        await p.goto(ctx.base + '/index.html')
        await p.evaluate("s=>localStorage.setItem('pcc_standalone_v1',s)", json.dumps(base_seed(tenders=tenders))); await p.reload()
        await p.wait_for_function('typeof S==="object"'); await p.click('nav [data-tab=backup]')
        await p.click('#ac-pwd summary'); await p.fill('#ac-email', email); await p.fill('#ac-pw', 'pw123456'); await p.click('#ac-in')
        await p.wait_for_function('CLOUD.user && CLOUD.fb && CLOUD.fb.F && TEAM.checked', timeout=15000)
        pages[email] = c
        return p
    lst = "S.tenders.map(t=>t.job_number+':'+(t.stage||'')+':'+(t.note||'')).sort().join(' ')"
    try:
        A = await login('a@dy.tw', [tracked('A1'), tracked('A2')])
        await A.fill('#tm-name', '得意營造'); await A.click('#tm-create'); await A.click('.pick [data-c=ok]')
        await A.wait_for_function("TEAM.role==='owner'")
        for e, r in [('b@dy.tw', 'editor'), ('c@dy.tw', 'viewer')]:
            await A.fill('#tm-email', e); await A.select_option('#tm-role', r); await A.click('#tm-add')
            await A.wait_for_function(f"TEAM.doc.memberEmails.includes('{e}')")
        # B 自己也追蹤 A1（空白）：併入時兩邊都有的標案要以公司清單為準，不能把公司的備註蓋掉
        await A.evaluate("S.tenders.find(t=>t.job_number==='A1').note='公司版'; save()"); await asyncio.sleep(2)
        B = await login('b@dy.tw', [tracked('B1'), tracked('A1')])
        await B.click('.pick [data-c=merge]')
        await A.wait_for_function('S.tenders.length===3', timeout=10000)
        await B.wait_for_function("S.tenders.length===3 && S.tenders.find(t=>t.job_number==='A1').note==='公司版'", timeout=10000)
        await asyncio.sleep(2)
        check(await A.evaluate("S.tenders.find(t=>t.job_number==='A1').note") == '公司版', '併入時不應蓋掉公司清單既有的內容')
        await A.evaluate("S.tenders.find(t=>t.job_number==='A1').note=''; save()")
        await B.wait_for_function("S.tenders.find(t=>t.job_number==='A1').note===''", timeout=10000)
        # 同步送出途中又改了別件：後改的不能被還原
        await B.wait_for_function('!TEAM.busy'); await B.evaluate("(async()=>{ S.tenders.find(t=>t.job_number==='A2').note='先'; saveLocal(); const pr=teamSync(S.teamBase); S.tenders.find(t=>t.job_number==='B1').note='後'; save(); await pr; })()")
        await A.wait_for_function("S.tenders.find(t=>t.job_number==='A2').note==='先' && S.tenders.find(t=>t.job_number==='B1').note==='後'", timeout=10000)
        await asyncio.sleep(2)
        check(await B.evaluate("S.tenders.find(t=>t.job_number==='B1').note") == '後', '同步途中的修改不應被還原')
        await B.evaluate("S.tenders.find(t=>t.job_number==='A2').note=''; S.tenders.find(t=>t.job_number==='B1').note=''; save()")
        await A.wait_for_function("S.tenders.find(t=>t.job_number==='A2').note==='' && S.tenders.find(t=>t.job_number==='B1').note===''", timeout=10000)
        await B.evaluate("S.tenders.find(t=>t.job_number==='A1').stage='bid'; save()")
        await A.wait_for_function("S.tenders.find(t=>t.job_number==='A1').stage==='bid'", timeout=10000)
        check(await A.evaluate("S.tenders.find(t=>t.job_number==='A1').by") == 'b@dy.tw', '應記錄是誰修改')
        await asyncio.gather(A.evaluate("S.tenders.find(t=>t.job_number==='A2').note='甲'; save()"), B.evaluate("S.tenders.find(t=>t.job_number==='B1').note='乙'; save()"))
        await A.wait_for_function("S.tenders.find(t=>t.job_number==='B1').note==='乙'", timeout=10000)
        await B.wait_for_function("S.tenders.find(t=>t.job_number==='A2').note==='甲'", timeout=10000)
        check(await A.evaluate(lst) == await B.evaluate(lst), '兩人同時修改後內容應一致')
        # 同一件標案：A 記押標金、B 同時改備註，兩邊都要保留
        await asyncio.gather(A.evaluate("setDep(S.tenders.find(t=>t.job_number==='A1'),{st:'paid',amt:300000}); save()"), B.evaluate("S.tenders.find(t=>t.job_number==='A1').note='同案備註'; save()"))
        await A.wait_for_function("S.tenders.find(t=>t.job_number==='A1').note==='同案備註'", timeout=10000)
        await B.wait_for_function("(S.tenders.find(t=>t.job_number==='A1').dep||{}).amt===300000", timeout=10000)
        # 唯讀分享：管理者建立，可編輯的成員改了清單也會更新分享內容
        await A.evaluate("shareCreate()"); await A.wait_for_function("!!(S.share&&S.shareHash)", timeout=10000)
        sid = await A.evaluate("S.share.id")
        await B.wait_for_function(f"S.share&&S.share.id==='{sid}'", timeout=10000)
        await B.evaluate("S.tenders.find(t=>t.job_number==='A2').stage='bid'; save()")
        for _ in range(60):
            if fb.db.get('shares/' + sid, {}).get('d', {}).get('updatedBy') == 'b@dy.tw': break
            await asyncio.sleep(0.25)
        check(fb.db.get('shares/' + sid, {}).get('d', {}).get('updatedBy') == 'b@dy.tw', '可編輯成員修改後，分享內容應自動更新')
        C = await login('c@dy.tw', [])
        await C.click('.pick [data-c=join]'); await C.wait_for_function('S.tenders.length===3', timeout=10000)
        v = fb.db['teams/t1']['v']
        await C.evaluate("S.tenders[0].note='不該存'; save()"); await asyncio.sleep(2)
        check('不該存' not in fb.db['teams/t1']['d']['data'], f'只能檢視的成員不應能修改（版本 {v}→{fb.db["teams/t1"]["v"]}, 最後修改 {fb.db["teams/t1"]["d"].get("updatedBy")}）')
        check('不該存' not in await C.evaluate(lst), f'只能檢視的成員畫面應還原：{await C.evaluate(lst)}')
        check(await B.evaluate("CLOUD.fb.F.updateDoc(teamRef(),{roles:{'b@dy.tw':'owner'}}).then(()=>'ok').catch(e=>e.code)") == 'permission-denied', '可編輯成員不應能改權限')
        check(json.loads(fb.db['users/uB']['d']['data'])['tenders'] == [], '加入公司清單後，個人帳號不應重複存標案')
        await A.click('[data-tm-del="c@dy.tw"]'); await A.click('.pick [data-c=ok]')
        await C.wait_for_function('!S.teamId', timeout=10000)
        check(await C.evaluate('S.tenders.length') == 3, '被移除的成員應保留一份清單')
        await A.click('#tm-drop'); await A.click('.pick [data-c=ok]')
        await B.wait_for_function('!S.teamId', timeout=10000)
        check(not errs, '頁面錯誤：' + ' | '.join(errs[:2]))
    finally:
        for c in pages.values():
            await c.close()


@test
async def email_link_login(ctx):
    """Email 登入連結：寄信、從連結登入（同一台、另一台需輸入 Email）、連結只能用一次、被加入公司清單後看到邀請"""
    from fake_firebase import FakeFirebase
    fb = FakeFirebase({'boss@dy.tw': ('pw123456', 'uBoss')})
    c = await ctx.browser.new_context(viewport={'width': 390, 'height': 844}, service_workers='block')
    await fb.setup(c); await c.route('**/pcc-api.openfun.app/**', ctx.mock.handle)
    errs = []
    try:
        boss = await c.new_page(); boss.on('pageerror', lambda e: errs.append(str(e)))
        await boss.goto(ctx.base + '/index.html'); await boss.click('nav [data-tab=backup]')
        await boss.click('#ac-pwd summary'); await boss.fill('#ac-email', 'boss@dy.tw'); await boss.fill('#ac-pw', 'pw123456'); await boss.click('#ac-in')
        await boss.wait_for_function('CLOUD.user && TEAM.checked', timeout=15000)
        await boss.fill('#tm-name', '得意營造'); await boss.click('#tm-create'); await boss.click('.pick [data-c=ok]')
        await boss.wait_for_function("TEAM.role==='owner'")
        await boss.fill('#tm-email', 'new@dy.tw'); await boss.click('#tm-add'); await boss.wait_for_function("TEAM.doc.memberEmails.includes('new@dy.tw')")
        # 新同事：另一個瀏覽器、從沒建過帳號
        c2 = await ctx.browser.new_context(viewport={'width': 390, 'height': 844}, service_workers='block')
        await fb.setup(c2); await c2.route('**/pcc-api.openfun.app/**', ctx.mock.handle)
        p = await c2.new_page(); p.on('pageerror', lambda e: errs.append(str(e)))
        await p.goto(ctx.base + '/index.html'); await p.click('nav [data-tab=backup]')
        await p.fill('#ac-email', 'New@dy.tw'); await p.click('#ac-link')
        await p.wait_for_function("document.getElementById('ac-msg').textContent.includes('已寄出')")
        check(fb.sent and fb.sent[-1][0] == 'new@dy.tw', '應寄出登入連結')
        link = fb.sent[-1][1]
        await p.goto(link)
        await p.wait_for_function('CLOUD.user && TEAM.checked', timeout=15000)
        check('oobCode' not in p.url, '登入後網址上的驗證碼應清掉')
        await p.wait_for_selector('.pick [data-c=join]'); await p.click('.pick [data-c=join]')
        await p.wait_for_function('S.teamId', timeout=10000)
        # 再用同一個連結 → 失效
        p2 = await c2.new_page(); await p2.goto(ctx.base + '/README.md'); await p2.evaluate("localStorage.removeItem('mockfbuser')")
        await p2.goto(link); await p2.wait_for_selector('#ask-em'); await p2.fill('#ask-em', 'new@dy.tw'); await p2.click('.pick [data-c=ok]')
        await p2.wait_for_function("CLOUD.err && CLOUD.err.includes('失效')", timeout=10000)
        # 另一台裝置開連結 → 要輸入 Email
        await p2.fill('#ac-email', 'new@dy.tw'); await p2.click('#ac-link'); await p2.wait_for_function("document.getElementById('ac-msg').textContent.includes('已寄出')")
        link2 = fb.sent[-1][1]
        c3 = await ctx.browser.new_context(service_workers='block'); await fb.setup(c3); await c3.route('**/pcc-api.openfun.app/**', ctx.mock.handle)
        p3 = await c3.new_page(); await p3.goto(link2)
        await p3.wait_for_selector('#ask-em'); await p3.fill('#ask-em', 'new@dy.tw'); await p3.click('.pick [data-c=ok]')
        await p3.wait_for_function('CLOUD.user', timeout=10000)
        await c3.close(); await c2.close()
        check(not errs, '頁面錯誤：' + ' | '.join(errs[:2]))
    finally:
        await c.close()


@test
async def export_order_dialog(ctx):
    """匯出前調整標案左右順序：快速排序、上下移、取消勾選，並記住順序"""
    ten = [dict(tracked(j), title=f'{j} 工程', last={'status': '公開招標公告', 'budget': b, 'deadline': d, 'timeline': [], 'winners': [], 'info': {'v': 99}})
           for j, b, d in [('A', 3e6, '115/12/30 17:00'), ('B', 9e6, '115/12/26 17:00'), ('C', 5e6, '116/01/05 17:00')]]
    p = await ctx.start(base_seed(tenders=ten))
    await p.evaluate("S.tenders.forEach(t=>t.last.info.v=INFO_V)")
    await p.click('nav [data-tab=tenders]')
    order = lambda: p.eval_on_selector_all('.exp-list li .exp-t b', 'x=>x.map(e=>e.textContent[0]).join("")')
    await p.click('details.exp>summary'); await p.click('[data-exp=xlsx]')
    check(await order() == 'ABC', f'預設應照標案頁順序：{await order()}')
    await p.click('[data-es=budget]'); check(await order() == 'BCA', f'預算排序錯誤：{await order()}')
    await p.click('[data-es=deadline]'); check(await order() == 'BAC', f'截止日排序錯誤：{await order()}')
    await p.click('[data-dn="0"]'); check(await order() == 'ABC', f'下移錯誤：{await order()}')
    await p.click('[data-up="2"]'); check(await order() == 'ACB', f'上移錯誤：{await order()}')
    await p.click('[data-ek="1"]')  # 不匯出 C
    async with p.expect_download() as dl:
        await p.click('[data-exp-go]')
    path = await (await dl.value).path()
    import zipfile, re
    xml = zipfile.ZipFile(path).read('xl/worksheets/sheet1.xml').decode()
    row1 = re.search(r'<row r="1".*?</row>', xml).group(0)
    names = re.findall(r'<t xml:space="preserve">([^<]*)</t>', row1)
    check(names == ['標案案號', 'A', 'B'], f'Excel 欄位順序應為 A、B（C 不匯出）：{names}')
    await p.click('details.exp>summary'); await p.click('[data-exp=xlsx]')
    check(await order() == 'ACB', '再次開啟應記住上次的順序')
    check(await p.eval_on_selector('[data-ek="1"]', 'e=>e.checked') is False, '應記住不匯出的標案')
    ctx.no_errors()


@test
async def delete_saved_company(ctx):
    p = await ctx.start(base_seed(company={'id': ME[0], 'name': ME[1]}, companies=[{'id': ME[0], 'name': ME[1]}, {'id': OT[0], 'name': OT[1]}, {'id': OT2[0], 'name': OT2[1]}],
                                  profiles={OT[0]: {'profile': {'x': 1}, 'kwOff': ['a']}}))
    await p.click('nav [data-tab=backup]')
    await p.evaluate("document.getElementById('co-card').classList.remove('shut')")
    check(await p.locator('#co-recent [data-co-del]').count() == 2, '應列出 2 家可刪除的公司')
    await p.click(f'[data-co-del="{OT[0]}"]'); await p.click('.pick [data-c=ok]')
    got = await p.evaluate("[S.companies.map(c=>c.id).join(), !!(S.profiles||{})['%s'], S.company.id]" % OT[0])
    check(got == [f'{ME[0]},{OT2[0]}', False, ME[0]], f'刪除後的清單不對：{got}')
    await p.reload(); await p.wait_for_function('typeof S==="object"')
    check(await p.evaluate("S.companies.length") == 2, '刪除應該被保存')
    ctx.no_errors()


ROC_JS = "ms=>{const x=new Date(ms+8*36e5);const p=n=>String(n).padStart(2,'0');return `${x.getUTCFullYear()-1911}/${p(x.getUTCMonth()+1)}/${p(x.getUTCDate())} ${p(x.getUTCHours())}:${p(x.getUTCMinutes())}`}"


@test
async def reminders_on_home_and_notifications(ctx):
    p = await ctx.start(base_seed())
    await p.evaluate("""roc=>{const R=eval(roc), now=Date.now(), mk=(j,t,L,st='prep')=>({unit_id:'1.1',job_number:j,title:t,stage:st,seen:[],last:Object.assign({status:'公開招標公告',timeline:[{date:20261201,type:'公開招標公告'}]},L)});
      S.tenders=[mk('A','明天截標案',{deadline:R(now+20*36e5)}), mk('B','三天後截標案',{deadline:R(now+60*36e5)}), mk('C','今天開標案',{deadline:R(now-30*36e5),open:R(now+2*36e5)},'bid'),
                 mk('D','已放棄案',{deadline:R(now+10*36e5)},'drop'), mk('E','押標金待退案',{status:'決標公告',award:9000000},'bid')];
      S.tenders[4].dep={st:'paid',amt:500000,paid:'2026-12-01'}; S.tenders[4].archived=new Date().toISOString(); S.tenders[4].result='lost'; save(); render();}""", ROC_JS)
    txt = (await p.text_content('#overview .rmd')).replace('\n', ' ')
    check('明天截標案' in txt and '今天開標案' in txt and '押標金待退案' in txt, f'首頁提醒缺項目：{txt}')
    check('已放棄案' not in txt and '三天後截標案' not in txt, f'放棄、3 天後的案子不該在今日提醒：{txt}')
    items = await p.evaluate("reminderItems().map(x=>x.k+':'+x.t.job_number).join(',')")
    check('d3:B' in items and 'd1:A' in items and 'open:C' in items and 'refund:E' in items, f'提醒項目不對：{items}')
    # 系統通知：只通知一次；關掉「開標當天」就不通知開標
    await p.evaluate("""()=>{window.__n=[]; S.notifyEnabled=true; S.remind={d3:true,d1:true,open:false};
      Object.defineProperty(window,'Notification',{value:{permission:'granted'},configurable:true});
      Object.defineProperty(navigator,'serviceWorker',{value:{getRegistration:async()=>({active:1,showNotification:async(t,o)=>window.__n.push(t+'|'+o.body)})}, configurable:true});}""")
    await p.evaluate('notifyUpdates([])')
    n1 = await p.evaluate('window.__n')
    check(len(n1) == 1 and '2 件' in n1[0] and '明天截標案' in n1[0] and '今天開標案' not in n1[0], f'通知內容不對：{n1}')
    await p.evaluate('notifyUpdates([])')
    check(len(await p.evaluate('window.__n')) == 1, '同一個時間點不該重複通知')
    ctx.no_errors()


@test
async def deposit_tracking(ctx):
    recs = open_recs('A'); recs[0]['detail']['領投開標:押標金額度'] = '新臺幣557萬7,500元'
    ctx.mock.tenders = {'A': recs}
    seed = base_seed(tenders=[tracked('A', stage='prep'), tracked('B', stage='bid', archived='2026-12-01T00:00:00Z', status='決標公告')])
    seed['tenders'][1]['last']['award'] = 1000; seed['tenders'][1]['result'] = 'lost'
    p = await ctx.start(seed)
    await p.evaluate("openTender('1.1','A')")
    await p.wait_for_selector('#dep-card')
    ph = await p.get_attribute('#dep-amt', 'placeholder')
    check('5,577,500' in ph, f'押標金應帶入公告金額：{ph}')
    await p.fill('#dep-amt', '557.75萬'); await p.press('#dep-amt', 'Tab')
    await p.select_option('#dep-st', 'paid')
    dep = await p.evaluate("S.tenders[0].dep")
    check(dep.get('amt') == 5577500 and dep.get('st') == 'paid' and dep.get('paid'), f'押標金沒存好：{dep}')
    await p.evaluate("closeSheet()")
    await p.evaluate("S.tenders[1].dep={st:'paid',amt:300000}; save(); render()")
    await p.click('nav [data-tab=tenders]'); await p.click('#t-view [data-tv=dep]')
    txt = (await p.text_content('#tenders')).replace('\n', ' ')
    check('可申請退還' in txt and '已繳未退' in txt, f'押標金頁缺彙總：{txt[:200]}')
    check(await p.locator('#tenders [data-dep-st]').count() == 2, '押標金頁應列 2 件')
    await p.select_option('#tenders [data-dep-st][data-ti="1"]', 'back')
    check(await p.evaluate("S.tenders[1].dep.st") == 'back' and await p.evaluate("!!S.tenders[1].dep.back"), '改成已退還應記下退還日')
    check('dep' in await p.evaluate("Object.keys(JSON.parse(exportData()).tenders[0]).join()"), '備份與共用清單要包含押標金')
    ctx.no_errors()


@test
async def actions_follow_the_right_tender_after_reorder(ctx):
    """畫面還沒更新時，共用清單／其他分頁新增或刪除了標案，按鈕不能改到別件"""
    ctx.mock.tenders = {'A': open_recs('A')}
    p = await ctx.start(base_seed(tenders=[tracked('A'), tracked('B'), tracked('C')]))
    await p.click('nav [data-tab=tenders]')
    # 背景新增一件在最前面（不重畫），再改 B 的階段
    await p.evaluate("S.tenders.unshift({unit_id:'1.1',job_number:'NEW',title:'新案',seen:[],last:{}})")
    await p.select_option('select[data-stage][data-k="1.1|B"]', 'bid')
    st = await p.evaluate("Object.fromEntries(S.tenders.map(t=>[t.job_number,t.stage||'']))")
    check(st['B'] == 'bid' and st['A'] != 'bid', f'改到錯的標案：{st}')
    # 背景刪掉 C 後，再按 C 的刪除兩次：不能刪到別件
    await p.evaluate("render(); S.tenders=S.tenders.filter(t=>t.job_number!=='C')")
    btn = 'button[data-del="tenders"][data-k="1.1|C"]'
    await p.evaluate(f"document.querySelector('{btn}').click(); document.querySelector('{btn}')?.click()")
    left = await p.evaluate("S.tenders.map(t=>t.job_number).sort().join()")
    check(left == 'A,B,NEW', f'不該刪到其他標案：{left}')
    # 標案頁開著時順序改變，押標金仍寫到同一件
    await p.evaluate("openTender('1.1','A')"); await p.wait_for_selector('#dep-card')
    await p.evaluate("S.tenders.unshift({unit_id:'1.1',job_number:'NEW2',title:'新案2',seen:[],last:{}})")
    await p.select_option('#dep-st', 'paid')
    check(await p.evaluate("(S.tenders.find(t=>t.job_number==='A').dep||{}).st") == 'paid' and not await p.evaluate("!!S.tenders.find(t=>t.job_number==='NEW2').dep"), '押標金寫到錯的標案')
    ctx.no_errors()


@test
async def deposit_bad_data_is_cleaned(ctx):
    bad = base_seed(tenders=[dict(tracked('A'), dep='壞掉'), dict(tracked('B'), dep={'amt': '很多', 'st': 'xx', 'paid': '昨天', 'zz': 1}), dict(tracked('C'), dep={'amt': 1000, 'st': 'paid', 'paid': '2026-12-01'})])
    ctx.mock.tenders = {'C': open_recs('C')}
    p = await ctx.start(bad)
    deps = await p.evaluate("S.tenders.map(t=>JSON.stringify(t.dep||null)).join(' ')")
    check(deps == 'null null {"amt":1000,"st":"paid","paid":"2026-12-01"}', f'押標金壞資料沒清乾淨：{deps}')
    await p.click('nav [data-tab=tenders]'); await p.click('#t-view [data-tv=dep]')
    await p.evaluate("openTender('1.1','C')"); await p.wait_for_selector('#dep-amt')
    await p.fill('#dep-amt', '一些錢'); await p.press('#dep-amt', 'Tab')
    check(await p.evaluate("S.tenders[2].dep.amt") == 1000, '看不懂的金額不應覆蓋原本的金額')
    check('看不懂' in (await p.text_content('#toast') or ''), '應提示金額格式')
    ctx.no_errors()



@test
async def share_link_read_only(ctx):
    """唯讀分享連結：建立、不用登入就能看、勾選內容、自動更新、換新連結、停止"""
    from fake_firebase import FakeFirebase
    fb = FakeFirebase({'a@dy.tw': ('pw123456', 'uA')})
    errs = []
    c = await ctx.browser.new_context(viewport={'width': 1000, 'height': 900}, service_workers='block')
    await fb.setup(c); await c.route('**/pcc-api.openfun.app/**', ctx.mock.handle)
    A = await c.new_page(); A.on('pageerror', lambda e: errs.append(f'A: {e}'))
    await A.goto(ctx.base + '/index.html')
    seed = base_seed(tenders=[dict(tracked('A1', stage='prep'), title='員林配水管線工程', note='內部備註不外流'), dict(tracked('A2', archived='2026-12-01T00:00:00Z'), title='已結案工程')])
    seed['tenders'][0]['last'].update({'deadline': '115/12/31 17:00', 'budget': 30000000, 'status': '公開招標公告'})
    await A.evaluate("s=>localStorage.setItem('pcc_standalone_v1',s)", json.dumps(seed)); await A.reload()
    await A.wait_for_function('typeof S==="object"'); await A.click('nav [data-tab=backup]')
    check('登入' in await A.text_content('#share'), '未登入時應提示先登入')
    await A.click('#ac-pwd summary'); await A.fill('#ac-email', 'a@dy.tw'); await A.fill('#ac-pw', 'pw123456'); await A.click('#ac-in')
    await A.wait_for_function('CLOUD.user && TEAM.checked', timeout=15000)
    await A.click('#share-card > .t') if await A.locator('#share-card.shut').count() else None
    await A.click('#sh-create'); await A.wait_for_function('!!(S.share && S.shareHash)', timeout=10000)
    sid = await A.evaluate('S.share.id')
    check(len(sid) == 16, '分享代號應夠長、猜不到')
    data = fb.db['shares/' + sid]['d']['data']
    check('員林配水管線工程' in data and '內部備註不外流' not in data and '已結案工程' not in data, '預設不應包含備註與歷史標案')
    url = await A.input_value('#sh-url')
    check(url.endswith('/share.html#' + sid), f'分享網址不對：{url}')
    # 不登入的人打開
    v = await ctx.browser.new_context(viewport={'width': 390, 'height': 800}, service_workers='block')
    await fb.setup(v); V = await v.new_page(); V.on('pageerror', lambda e: errs.append(f'V: {e}'))
    await V.goto(ctx.base + '/share.html#' + sid); await V.wait_for_selector('.card')
    txt = await V.text_content('main')
    check('員林配水管線工程' in txt and '備標中' in txt and '3,000 萬元' in txt, f'唯讀頁內容不對：{txt[:200]}')
    check(await V.evaluate('localStorage.length') == 0, '唯讀頁不應寫入看的人的瀏覽器資料')
    check(await V.evaluate("document.documentElement.scrollWidth - innerWidth") <= 1, '手機寬度不應橫向捲動')
    # 沒登入的人不能改
    r = await V.evaluate(f"fetch('http://mock.fb/doc/shares/{sid}',{{method:'PUT',body:JSON.stringify({{d:{{data:'x',uid:'hack'}}}})}}).then(r=>r.json())")
    check(r.get('error') == 'permission-denied', '沒登入的人不應能改分享內容')
    # 勾選備註、修改階段 → 自動更新
    await A.check('#sh-o-note'); await A.evaluate("S.tenders[0].stage='bid'; save()")
    for _ in range(60):
        d = fb.db['shares/' + sid]['d']['data']
        if '內部備註不外流' in d and '已投標' in d: break
        await asyncio.sleep(0.25)
    await V.reload(); await V.wait_for_selector('.card')
    txt = await V.text_content('main')
    check('內部備註不外流' in txt and '已投標' in txt, f'勾選備註、改階段後唯讀頁應更新：{txt[:200]}')
    # 換新連結：舊的失效
    await A.click('#sh-renew'); await A.wait_for_function(f"S.share.id!=='{sid}' && !!S.shareHash", timeout=10000)
    sid2 = await A.evaluate('S.share.id')
    check(('shares/' + sid) not in fb.db and ('shares/' + sid2) in fb.db, '換新連結後舊連結應刪除')
    await V.reload(); await V.wait_for_selector('.empty')
    check('停止' in await V.text_content('main'), '舊連結應顯示已停止')
    # 停止分享
    await A.click('#sh-stop'); await A.click('#sh-stop'); await A.wait_for_function('!S.share', timeout=10000)
    check(('shares/' + sid2) not in fb.db, '停止分享應刪除雲端內容')
    check(not errs, '頁面錯誤：' + '；'.join(errs))
    await v.close(); await c.close()


@test
async def amounts_notes_and_import_are_safe(ctx):
    p = await ctx.start(base_seed(tenders=[tracked('A'), tracked('B')]))
    # 押標金文字 → 數字：後面括號的條次不算、小數要對、比例保留原文
    got = await p.evaluate("['新臺幣22萬元整(詳投標須知第32點)','136萬9000元整','3,450,000元','1.5億元整','標價之5%','百分之5','557萬7,500元'].map(cnAmount).join()")
    check(got == '220000,1369000,3450000,150000000,,,5577500', f'金額解析不對：{got}')
    # 匯入的備份不能自帶查詢結果（避免夾帶 HTML）
    evil = json.dumps({'vendors': [{'name': '甲', 'last': {'won': '<img src=x onerror=window.__x=1>', 'awards': 1, 'recent': []}}],
                       'tenders': [{'unit_id': '1.1', 'job_number': 'E', 'last': {'round': '<img src=x onerror=window.__x=1>', 'fails': '<img src=x onerror=window.__x=1>', 'timeline': [{'date': '<img src=x onerror=window.__x=1>', 'type': 'x'}]}}]})
    await p.evaluate("v=>{document.querySelector('#io').value=v}", evil)
    await p.evaluate("readIO().then(d=>{ if(d) applyData(d,false); })"); await p.wait_for_timeout(300)
    for tab in ['events', 'tenders', 'vendors']:
        await p.click(f'nav [data-tab={tab}]')
    await p.wait_for_timeout(300)
    check(await p.evaluate("!window.__x && !document.querySelector('#tenders img, #vendors img, #events img')"), '匯入的內容不應被當成 HTML 執行')
    # 就算本機資料裡有奇怪的值，也只當文字顯示
    await p.evaluate("S.tenders[0].last.round='<img src=x onerror=window.__x=1>'; S.tenders[0].last.timeline=[{date:'<img src=x onerror=window.__x=1>',type:'x'}]; render()")
    await p.wait_for_timeout(200)
    check(await p.evaluate("!window.__x && !document.querySelector('#tenders img')"), '次數、日期欄位應跳脫')
    # 備註打到一半畫面重畫：內容和游標要留著，而且已經存起來
    await p.evaluate("S.tenders[0].last.round=1; S.tenders[0].last.timeline=[]; render()")
    await p.click('nav [data-tab=tenders]')
    inp = p.locator('#tenders input[data-note]').first; await inp.click(); await inp.type('打到一半')
    await p.evaluate("render()")
    await p.keyboard.type('繼續打')
    check(await p.evaluate("document.activeElement.value") == '打到一半繼續打', '重畫後應該還能接著輸入')
    check(await p.evaluate("S.tenders[0].note") == '打到一半繼續打', '備註應該邊打邊記')
    # 匯出檔名用台灣日期
    tw = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=8)).strftime('%Y-%m-%d')
    check(await p.evaluate("twToday()") == tw, '日期應該用台灣時間')
    check(await p.evaluate("twDate('2026-12-26T23:30:00.000Z')") == '2026-12-27', '移入歷史的日期應換成台灣日期')
    ctx.no_errors()


@test
async def personal_sync_merges_two_devices(ctx):
    """同一個帳號兩台裝置：一台離線時改備註、刪標案，另一台同時改階段、加標案，重新連線後兩邊的修改都要留著"""
    from fake_firebase import FakeFirebase
    fb = FakeFirebase({'a@dy.tw': ('pw123456', 'uA')})
    cs, errs = [], []

    async def login(tenders):
        c = await ctx.browser.new_context(viewport={'width': 1000, 'height': 900}, service_workers='block'); cs.append(c)
        await fb.setup(c); await c.route('**/pcc-api.openfun.app/**', ctx.mock.handle)
        p = await c.new_page(); p.on('pageerror', lambda e: errs.append(str(e)))
        await p.goto(ctx.base + '/index.html')
        await p.evaluate("s=>localStorage.setItem('pcc_standalone_v1',s)", json.dumps(base_seed(tenders=tenders))); await p.reload()
        await p.wait_for_function('typeof S==="object"'); await p.click('nav [data-tab=backup]')
        await p.click('#ac-pwd summary'); await p.fill('#ac-email', 'a@dy.tw'); await p.fill('#ac-pw', 'pw123456'); await p.click('#ac-in')
        await p.wait_for_function('CLOUD.user && CLOUD.fb && CLOUD.fb.F && TEAM.checked && !CLOUD.busy && S.cloudBase', timeout=15000)
        return p
    lst = "S.tenders.map(t=>t.job_number+':'+(t.stage||'')+':'+(t.note||'')).sort().join(' ')"
    try:
        P1 = await login([tracked('A'), tracked('B'), tracked('C')])
        P2 = await login([])
        await P2.wait_for_function('S.tenders.length===3', timeout=10000)
        # 手機（P2）離線：改 A 的備註、刪掉 B、清掉 token
        await P1.evaluate("S.token='tok123'; save()"); await P2.wait_for_function("S.token==='tok123'", timeout=10000)
        await P2.evaluate("CLOUD.unsub(); CLOUD.unsub=null; S.tenders.find(t=>t.job_number==='A').note='手機備註'; S.tenders=S.tenders.filter(t=>t.job_number!=='B'); S.recDays=30; saveLocal()")
        # 電腦（P1）同時：改 A 的階段、改 C 的備註、加入 D
        await P1.evaluate("S.tenders.find(t=>t.job_number==='A').stage='bid'; S.tenders.find(t=>t.job_number==='C').note='電腦備註'; S.tenders.push({unit_id:'1.1',job_number:'D',title:'D',note:'',stage:''}); save()")
        for _ in range(40):
            if '電腦備註' in fb.db['users/uA']['d']['data']: break
            await asyncio.sleep(0.25)
        # 手機恢復連線
        await P2.evaluate("cloudPull()")
        want = 'A:bid:手機備註 C::電腦備註 D::'
        await P2.wait_for_function(f"!CLOUD.busy && ({lst})==='{want}'", timeout=10000)
        await P1.wait_for_function(f"({lst})==='{want}'", timeout=10000)
        check(await P1.evaluate("S.recDays") == 30 and await P2.evaluate("S.token") == 'tok123', '設定各自的修改也要保留')
        await asyncio.sleep(2)
        check(await P1.evaluate(lst) == want and await P2.evaluate(lst) == want, '合併後不應再跳回去')
        # 兩台同時送出：後送的不能把先送的蓋掉
        await asyncio.gather(P1.evaluate("S.tenders.find(t=>t.job_number==='C').stage='eval'; save()"), P2.evaluate("S.tenders.find(t=>t.job_number==='D').note='同時改'; saveLocal(); cloudPull()"))
        want2 = 'A:bid:手機備註 C:eval:電腦備註 D::同時改'
        await P1.wait_for_function(f"({lst})==='{want2}'", timeout=10000)
        await P2.evaluate("cloudPull()"); await P2.wait_for_function(f"({lst})==='{want2}'", timeout=10000)
        check(not errs, '頁面錯誤：' + ' | '.join(errs[:2]))
    finally:
        for c in cs:
            await c.close()


# ---------- 執行 ----------
async def main():
    only = sys.argv[1:]
    port = free_port(); base = f'http://127.0.0.1:{port}'
    srv = subprocess.Popen([sys.executable, '-m', 'http.server', str(port), '--bind', '127.0.0.1'], cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.8)
    failed = []
    try:
        async with async_playwright() as pw:
            kw = {'executable_path': os.environ['CHROME_PATH']} if os.environ.get('CHROME_PATH') else {}
            browser = await pw.chromium.launch(**kw)
            for fn in TESTS:
                if only and not any(o in fn.__name__ for o in only):
                    continue
                t0 = time.time()
                try:
                    async with Ctx(browser, base, Mock()) as ctx:
                        await asyncio.wait_for(fn(ctx), 120)
                    print(f'✓ {fn.__name__} ({time.time() - t0:.1f}s)', flush=True)
                except Exception as e:
                    failed.append(fn.__name__)
                    msg = str(e) or traceback.format_exc(limit=2)
                    print(f'✗ {fn.__name__}: {msg}', flush=True)
            await browser.close()
    finally:
        srv.terminate()
    print(f'\n{"全部通過" if not failed else "失敗 " + str(len(failed)) + " 項：" + ", ".join(failed)}')
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    asyncio.run(main())
