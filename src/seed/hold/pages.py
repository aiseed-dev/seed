# SPDX-License-Identifier: AGPL-3.0-or-later
"""預かりの頁（設計書 §5.27 の 10、13、15、17、28〜30）。素の HTML と、頁の中の script（外の物は読まない）。

手本は公開の seed の入る頁（server/pages.py の login_html）。呼ぶのは同じオリジンの口だけ。
本人の頁の物を変える操作は POST で、頁の印（X-Seed-Page の頭の行か、form の page の欄）を付ける。
使う人に出る文は、です・ますで短く。
"""

from __future__ import annotations

import html

CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; "
    "img-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

CSS = """
:root{--bg:#fbfaf6;--fg:#1f2a1c;--muted:#5d6b58;--line:#d9dccf;--card:#fff;--accent:#3f6b2f;--warn:#9a3412}
@media (prefers-color-scheme:dark){:root{--bg:#161a14;--fg:#e6eadf;--muted:#a3ad9b;--line:#333b2e;--card:#1e241b;
--accent:#9cc98a;--warn:#fdba74}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.7 system-ui,-apple-system,"Hiragino Sans",
"Noto Sans JP",sans-serif}
main{max-width:40rem;margin:0 auto;padding:1.2rem 1rem 3rem}
h1{font-size:1.5rem;margin:.4rem 0 1rem}h2{font-size:1.15rem;margin:2rem 0 .5rem}
button.go{font:inherit;font-weight:700;padding:.6rem 1.4rem;border:1px solid var(--accent);border-radius:999px;
background:var(--accent);color:var(--bg);cursor:pointer}
button.go:disabled{opacity:.5;cursor:default}
button.warn{background:var(--warn);border-color:var(--warn)}
button.small{font:inherit;padding:.2rem .8rem;border:1px solid var(--line);border-radius:999px;background:var(--card);
color:var(--fg);cursor:pointer}
label.code{display:block;margin:0 0 .4rem}
input.code{font:inherit;font-size:1.1rem;width:100%;max-width:20rem;padding:.45rem .7rem;border:1px solid var(--line);
border-radius:.4rem;background:var(--card);color:var(--fg)}
p.pickup{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:2.6rem;font-weight:700;
letter-spacing:.12em;margin:.5rem 0;line-height:1.3}
.notice{border-left:4px solid var(--warn);padding:.2rem .8rem}
.muted{color:var(--muted)}
.say:empty{display:none}
ul.rows{list-style:none;padding:0;margin:0}ul.rows li{border-bottom:1px solid var(--line);padding:.5rem 0;
overflow-wrap:anywhere}
"""

# 頁の中の script の共の部品。端末の答えは base64url の JSON にして送る（py_webauthn が読む形）
COMMON_JS = """
"use strict";
function $(id){return document.getElementById(id);}
function enc(buf){var a=new Uint8Array(buf),s="";for(var i=0;i<a.length;i++){s+=String.fromCharCode(a[i]);}
return btoa(s).replace(/\\+/g,"-").replace(/\\//g,"_").replace(/=+$/,"");}
function dec(t){t=String(t).replace(/-/g,"+").replace(/_/g,"/");while(t.length%4){t+="=";}
var s=atob(t),a=new Uint8Array(s.length);for(var i=0;i<s.length;i++){a[i]=s.charCodeAt(i);}return a.buffer;}
function say(el,text){el.textContent=text||"";}
function words(r){var d=r.body&&r.body.detail;if(Array.isArray(d)&&d.length){return String(d[0]);}
if(typeof d==="string"&&d){return d;}return "うまくいきませんでした。少し待ってから、もう一度押してください。";}
function mark(){var m=document.querySelector('meta[name="seed-page"]');return m?m.content:"";}
async function post(path,body){var h={"content-type":"application/json"},p=mark();if(p){h["x-seed-page"]=p;}
var r=await fetch(path,{method:"POST",headers:h,body:JSON.stringify(body||{}),cache:"no-store",credentials:"same-origin"});
var j={};try{j=await r.json();}catch(e){}return {ok:r.ok,status:r.status,body:j};}
function cancelled(e){return e&&(e.name==="NotAllowedError"||e.name==="AbortError");}
var CANCEL="途中でやめました。もう一度押すと、やり直せます。";
var NOKEY=!window.PublicKeyCredential||!navigator.credentials;
async function getKey(pk){pk.challenge=dec(pk.challenge);(pk.allowCredentials||[]).forEach(function(c){c.id=dec(c.id);});
var c=await navigator.credentials.get({publicKey:pk});var r=c.response;
return {id:c.id,rawId:enc(c.rawId),type:c.type,response:{clientDataJSON:enc(r.clientDataJSON),
authenticatorData:enc(r.authenticatorData),signature:enc(r.signature),userHandle:r.userHandle?enc(r.userHandle):null},
clientExtensionResults:c.getClientExtensionResults?c.getClientExtensionResults():{}};}
async function makeKey(pk){pk.challenge=dec(pk.challenge);pk.user.id=dec(pk.user.id);
(pk.excludeCredentials||[]).forEach(function(c){c.id=dec(c.id);});
var c=await navigator.credentials.create({publicKey:pk});var r=c.response;
var ans={id:c.id,rawId:enc(c.rawId),type:c.type,response:{clientDataJSON:enc(r.clientDataJSON),
attestationObject:enc(r.attestationObject),transports:r.getTransports?r.getTransports():[]},
clientExtensionResults:c.getClientExtensionResults?c.getClientExtensionResults():{}};
if(c.authenticatorAttachment){ans.authenticatorAttachment=c.authenticatorAttachment;}return ans;}
"""

SECOND_KEY = (
    "端末を無くすと、入れなくなります。もう一台のスマートフォンや PC でも入れる様に、"
    "本人の頁で二つ目のパスキーを足してください。"
)
NOT_READY = "パスキーは準備中です。"
NO_BROWSER_KEY = "このブラウザーではパスキーを使えません。新しいブラウザーで開いてください。"


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def page(title: str, body: str, script: str = "", mark: str = "") -> str:
    """頁の外枠。mark は頁の印（本人の頁だけ）。"""
    meta = f'<meta name="seed-page" content="{_e(mark)}">' if mark else ""
    js = f"<script>(function(){{{COMMON_JS}{script}}})();</script>" if script else ""
    return f"""<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">{meta}
<title>{_e(title)}</title>
<meta name="color-scheme" content="light dark">
<style>{CSS}</style></head><body>
<main>
{body}
</main>
{js}
</body></html>
"""


def simple(title: str, text: str) -> str:
    return page(title, f"<h1>{_e(title)}</h1>\n<p>{_e(text)}</p>")


# ---------------------------------------------------------------- 登録（§5.27 の 10）

ENROL_JS = """
if(NOKEY){$("nokey").hidden=false;$("reg").disabled=true;return;}
$("reg").addEventListener("click",async function(){
var msg=$("say"),field=$("code"),code=field.value.trim();say(msg,"");
if(!code){say(msg,"登録用のコードを入れてください。");return;}
this.disabled=true;
try{
var o=await post("/api/enrol/options",{code:code});if(!o.ok){say(msg,words(o));return;}
var ans=await makeKey(o.body.options);
var v=await post("/api/enrol/verify",{code:code,state:o.body.state,credential:ans});
if(!v.ok){say(msg,words(v));return;}
field.value="";$("form").hidden=true;$("done").hidden=false;
}catch(e){say(msg,cancelled(e)?CANCEL:"パスキーを作れませんでした。もう一度押してください。");}
finally{code="";this.disabled=false;}
});
"""


def enrol_html(ready: bool) -> str:
    """登録の頁。登録用のコードは頁の欄に打つ（URL に入れない）。登録の後に二つ目のパスキーを勧める。"""
    if not ready:
        return page("登録", f'<h1>登録</h1>\n<p class="notice">{_e(NOT_READY)}</p>')
    body = f"""<h1>登録</h1>
<p>渡された登録用のコードで、あなたの記録の置き場を作ります。この端末にパスキーが作られます。</p>
<p class="notice" id="nokey" hidden>{_e(NO_BROWSER_KEY)}</p>
<div id="form">
<p><label class="code" for="code">登録用のコード</label>
<input class="code" id="code" type="text" autocomplete="off" autocapitalize="off" spellcheck="false"></p>
<p><button class="go" id="reg" type="button">パスキーを作る</button></p>
<p class="say" id="say" role="status" aria-live="polite"></p>
</div>
<div id="done" hidden>
<p>パスキーを作りました。次からは、パスキーだけで入れます。</p>
<h2>二つ目のパスキー</h2>
<p>{_e(SECOND_KEY)}</p>
<p><a href="/me">本人の頁を開く</a></p>
</div>"""
    return page("登録", body, ENROL_JS)


# ---------------------------------------------------------------- 入る（§5.27 の 13）

LOGIN_JS = """
if(NOKEY){$("nokey").hidden=false;$("go").disabled=true;return;}
var d=document.body.querySelector("main").dataset.d||"";
$("go").addEventListener("click",async function(){
var msg=$("say");say(msg,"");$("got").hidden=true;this.disabled=true;
try{
var o=await post("/api/login/options",{d:d});if(!o.ok){say(msg,words(o));return;}
var ans=await getKey(o.body.options);
var v=await post("/api/login/verify",{state:o.body.state,credential:ans,d:d});
if(!v.ok){say(msg,words(v));return;}
var c=String(v.body.code||"");$("code").textContent=c.slice(0,4)+" "+c.slice(4);$("got").hidden=false;
}catch(e){say(msg,cancelled(e)?CANCEL:"パスキーを使えませんでした。もう一度押してください。");}
finally{this.disabled=false;}
});
"""


def short_mark(d: str) -> str:
    """入る頁とアプリに出す短い印（d の頭 6 字。例 "A1-B2-C3"）。アプリ（C）も同じ式で出す（検-095）。"""
    return "-".join(d[i : i + 2] for i in (0, 2, 4)).upper()


def login_html(ready: bool, d: str) -> str:
    """アプリに入るための数字（受け取りコード）を出す頁。d はアプリが作った乱数の sha256（hex。形は見てある）。

    頁とアプリに同じ短い印を出し、同じ時だけパスキーを使う様に書く（他人が作った頁で出た数字を教えない。検-095）。
    """
    if not ready:
        return page("入る", f'<h1>入る</h1>\n<p class="notice">{_e(NOT_READY)}</p>')
    body = f"""<h1>入る</h1>
<p>アプリに入るための数字を、ここで受け取ります。</p>
<p class="pickup" id="mark">{_e(short_mark(d))}</p>
<p class="notice">アプリに出ている印と同じ時だけ、パスキーを使ってください。違う時は、この頁を閉じてください。</p>
<p class="notice" id="nokey" hidden>{_e(NO_BROWSER_KEY)}</p>
<p>ボタンを押すと、スマートフォンや PC が、指紋や顔、PIN で本人かどうかを確かめます。</p>
<p><button class="go" id="go" type="button">パスキーで入る</button></p>
<div id="got" hidden>
<p class="pickup" id="code"></p>
<p>この数字を、5 分以内にアプリに打ってください。この数字は、この頁を開いたアプリでだけ使えます。</p>
<p class="notice">この数字は人に教えません。あなたのアプリに打つ物です。</p>
</div>
<p class="say" id="say" role="status" aria-live="polite"></p>"""
    out = page("入る", body, LOGIN_JS)
    return out.replace("<main>", f'<main data-d="{_e(d)}">', 1)


# ---------------------------------------------------------------- 本人の頁（§5.27 の 15、17、28〜30）

ME_LOGIN_JS = """
if(NOKEY){$("nokey").hidden=false;$("go").disabled=true;return;}
$("go").addEventListener("click",async function(){
var msg=$("say");say(msg,"");this.disabled=true;
try{
var o=await post("/api/login/options",{});if(!o.ok){say(msg,words(o));return;}
var ans=await getKey(o.body.options);
var v=await post("/api/login/verify",{state:o.body.state,credential:ans});
if(!v.ok){say(msg,words(v));return;}
location.reload();
}catch(e){say(msg,cancelled(e)?CANCEL:"パスキーを使えませんでした。もう一度押してください。");}
finally{this.disabled=false;}
});
"""


def me_login_html(ready: bool) -> str:
    """本人の頁（まだ入っていない時）。"""
    if not ready:
        return page("本人の頁", f'<h1>本人の頁</h1>\n<p class="notice">{_e(NOT_READY)}</p>')
    body = f"""<h1>本人の頁</h1>
<p>預けた記録の持ち出しや、Claude との繋ぎは、ここでします。パスキーで入ってください。</p>
<p class="notice" id="nokey" hidden>{_e(NO_BROWSER_KEY)}</p>
<p><button class="go" id="go" type="button">パスキーで入る</button></p>
<p class="say" id="say" role="status" aria-live="polite"></p>
<p class="muted">初めての時は、<a href="/enrol">登録の頁</a>で、渡された登録用のコードを使ってください。</p>"""
    return page("本人の頁", body, ME_LOGIN_JS)


ME_JS = """
async function step(btn,fn){var msg=$("say-"+btn.id);say(msg,"");btn.disabled=true;
try{await fn(msg);}catch(e){say(msg,cancelled(e)?CANCEL:"うまくいきませんでした。もう一度押してください。");}
finally{btn.disabled=false;}}
function on(id,fn){var b=$(id);if(b){b.addEventListener("click",function(){step(b,fn);});}}
on("connect",async function(msg){var r=await post("/me/connect",{});
say(msg,r.ok?"10 分の間に、Claude のアプリで「seed の預かり」を繋いでください。":words(r));});
on("reauth",async function(msg){if(NOKEY){say(msg,"このブラウザーではパスキーを使えません。");return;}
var o=await post("/me/reauth",{});if(!o.ok){say(msg,words(o));return;}
var ans=await getKey(o.body.options);var v=await post("/me/reauth",{state:o.body.state,credential:ans});
if(!v.ok){say(msg,words(v));return;}location.reload();});
on("addkey",async function(msg){if(NOKEY){say(msg,"このブラウザーではパスキーを使えません。");return;}
var o=await post("/me/passkeys",{});if(!o.ok){say(msg,words(o));return;}
var ans=await makeKey(o.body.options);var v=await post("/me/passkeys",{state:o.body.state,credential:ans});
if(!v.ok){say(msg,words(v));return;}location.reload();});
on("delete",async function(msg){if(!$("sure").checked){say(msg,"消してよい時は、上の印を付けてください。");return;}
var r=await post("/me/delete",{});if(!r.ok){say(msg,words(r));return;}
document.querySelector("main").innerHTML=r.status===202?"<h1>消しています</h1><p>受けている途中の物が済んだら、続きは自動で進みます。</p>":"<h1>消しました</h1><p>あなたの記録の置き場を消しました。</p>";});
function revoker(cls,path,box){document.querySelectorAll("button."+cls).forEach(function(b){b.addEventListener("click",async function(){
b.disabled=true;var r=await post(path(b.dataset.id),{});
if(r.ok){location.reload();}else{b.disabled=false;say($(box),words(r));}});});}
revoker("app-revoke",function(i){return "/me/apps/"+encodeURIComponent(i)+"/revoke";},"say-apps");
revoker("key-revoke",function(i){return "/me/passkeys/"+encodeURIComponent(i)+"/revoke";},"say-addkey");
document.querySelectorAll("button.revoke").forEach(function(b){b.addEventListener("click",async function(){
b.disabled=true;var r=await post("/me/connections/"+encodeURIComponent(b.dataset.id)+"/revoke",{});
if(r.ok){location.reload();}else{b.disabled=false;say($("say-conn"),words(r));}});});
"""

AFTER_DELETE = [
    "記録の行（あなたの番号と、した事の名だけ。中身は入りません）",
    "機械の監査の記録（誰が置き場を開いたか）",
    "控え（控えが出来たら、その日数で消えます）",
    "Claude の側の繋ぎの登録（Claude のアプリの設定から外せます）",
    "Claude との会話（Anthropic の側の物です）",
    "Cloudflare が通した記録",
]


def me_html(
    nick: str,
    mark: str,
    recent: int,
    connections: list[dict],
    lines: list[dict],
    keys: list[dict],
    apps: list[dict] = (),
) -> str:
    """本人の頁（入っている時）。recent は入り直してからの残りの秒（0 なら入り直しが要る）。

    keys は {"ref", "name", "created", "last_used"}（ref は外す時の印。鍵の番号は出さない）。
    apps はアプリの入口 {"id", "created", "last_used"}。
    """
    dis = "" if recent else " disabled"
    approws = (
        "".join(
            f'<li>アプリ　<span class="muted">入った日 {_e(str(a.get("created", ""))[:10])}　'
            f"最後に使った日 {_e(str(a.get('last_used', ''))[:10] or 'まだ')}</span> "
            f'<button class="small app-revoke" type="button" data-id="{_e(a["id"])}"{dis}>取り消す</button></li>'
            for a in apps
        )
        or "<li>ありません。</li>"
    )
    conn = (
        "".join(
            f"<li>{_e(c.get('client_id') or 'Claude')}　範囲: {_e('読む・書く' if 'write' in c.get('scope', []) else '読むだけ')}"
            f'<br><span class="muted">繋いだ日 {_e(str(c.get("since", ""))[:10])}　'
            f"最後に使った日 {_e(str(c.get('last_used', ''))[:10] or 'まだ')}</span> "
            f'<button class="small revoke" type="button" data-id="{_e(c["family"])}"'
            f"{'' if recent else ' disabled'}>取り消す</button></li>"
            for c in connections
        )
        or "<li>まだ繋いでいません。</li>"
    )
    rows = (
        "".join(
            f'<li><span class="muted">{_e(str(r.get("ts", ""))[:19].replace("T", " "))}</span>　'
            f"{_e(r.get('action', ''))}　{_e(r.get('detail', ''))}</li>"
            for r in lines
        )
        or "<li>まだありません。</li>"
    )
    keyrows = (
        "".join(
            f'<li>{_e(k.get("name", ""))}　<span class="muted">作った日 {_e(k.get("created", ""))}　'
            f"最後に使った日 {_e(k.get('last_used', '') or 'まだ')}"
            f"{'　使えません' if k.get('state') != 'live' else ''}</span>"
            + (
                f' <button class="small key-revoke" type="button" data-id="{_e(k["ref"])}"{dis}>外す</button>'
                if k.get("ref") and len(keys) > 1
                else ""
            )
            + "</li>"
            for k in keys
        )
        or "<li>ありません。</li>"
    )
    off = "" if recent else " disabled"
    gate = (
        f"<p>入り直したので、あと {max(1, recent // 60)} 分ほど、持ち出し・消す・鍵を足す・取り消すが出来ます。</p>"
        if recent
        else "<p>持ち出し・消す・鍵を足す・取り消すの前に、パスキーで入り直してください（5 分の間だけ出来ます）。</p>"
    )
    after = "".join(f"<li>{_e(x)}</li>" for x in AFTER_DELETE)
    body = f"""<h1>本人の頁</h1>
<p>{_e(nick)} さんの記録の置き場です。</p>
<h2>Claude と繋ぐ</h2>
<p>押してから 10 分の間だけ、Claude のアプリから繋げます。</p>
<p><button class="go" id="connect" type="button">Claude と繋ぐ</button></p>
<p class="say" id="say-connect" role="status" aria-live="polite"></p>
<h2>繋がっている Claude</h2>
<ul class="rows">{conn}</ul>
<p class="say" id="say-conn" role="status" aria-live="polite"></p>
<h2>した事の行</h2>
<p class="muted">受けた写真や、Claude が使った道具の名と日です。中身は書いていません。</p>
<ul class="rows">{rows}</ul>
<h2>入り直す</h2>
{gate}
<p><button class="go" id="reauth" type="button">パスキーで入り直す</button></p>
<p class="say" id="say-reauth" role="status" aria-live="polite"></p>
<h2>アプリの入口</h2>
<p>スマートフォンを無くした時は、別の端末でここに入って、無くした端末の入口とパスキーを外してください。</p>
<ul class="rows">{approws}</ul>
<p class="say" id="say-apps" role="status" aria-live="polite"></p>
<h2>パスキー</h2>
<ul class="rows">{keyrows}</ul>
<p class="muted">最後の一つは外せません。</p>
<p>{_e(SECOND_KEY)}</p>
<p><button class="go" id="addkey" type="button"{off}>この端末のパスキーを足す</button></p>
<p class="say" id="say-addkey" role="status" aria-live="polite"></p>
<h2>持ち出し</h2>
<p>預けた記録の全部を、zip のファイルで受け取ります。</p>
<form method="post" action="/me/export"><input type="hidden" name="page" value="{_e(mark)}">
<button class="go" type="submit"{off}>持ち出す</button></form>
<h2>消す</h2>
<p class="notice">消す前に、上の「持ち出す」で手元に残してください。PC を持っていない時は、消すとどこにも残りません。</p>
<p>押すと、すぐに全部が消えます。取り消せません。</p>
<p>消した後も残る物:</p>
<ul>{after}</ul>
<p><label><input type="checkbox" id="sure"> 持ち出しは済みました。消してかまいません。</label></p>
<p><button class="go warn" id="delete" type="button"{off}>全部を消す</button></p>
<p class="say" id="say-delete" role="status" aria-live="polite"></p>"""
    return page("本人の頁", body, ME_JS, mark=mark)
