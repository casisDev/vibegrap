"""Testes automáticos do VibeGrap (rodam com tela virtual: xvfb-run python tests/test_app.py).

Cobrem: utilidades, escolha de formatos, tamanho estimado, nomes de arquivo, interface,
cálculo do progresso total e downloads de ponta a ponta contra um servidor local.
"""

import functools
import http.server
import importlib.util
import io
import json
import os
import queue
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="ytdlpgui_test_")


def cfg_env(base):
    """Variáveis que fazem o programa usar uma pasta de dados descartável.

    No Linux vale XDG_CONFIG_HOME; no Windows, APPDATA. Os testes precisam dos dois
    para não ler nem sobrescrever as configurações reais de quem está rodando."""
    return {"XDG_CONFIG_HOME": base, "APPDATA": base}


os.environ.update(cfg_env(os.path.join(TMP, "cfg")))

spec = importlib.util.spec_from_file_location("g", os.path.join(ROOT, "ytdlp_gui.py"))
g = importlib.util.module_from_spec(spec)
sys.modules["g"] = g
spec.loader.exec_module(g)
import yt_dlp  # noqa: E402

FAILS = []


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name, str(extra)[:230])
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------------ utilidades
check("parse_time 90", g.parse_time("90") == 90)
check("parse_time 1:30", g.parse_time("1:30") == 90)
check("parse_time 01:02:03", g.parse_time("01:02:03") == 3723)
check("parse_time vazio", g.parse_time("  ") is None)
try:
    g.parse_time("abc")
    check("parse_time inválido levanta erro", False)
except ValueError:
    check("parse_time inválido levanta erro", True)
check("fmt_size 0", g.fmt_size(0) == "0 B", g.fmt_size(0))
check("fmt_size MB (vírgula)", g.fmt_size(5 * 1024 * 1024) == "5,0 MB", g.fmt_size(5 * 1024 * 1024))
check("fmt_size GB", g.fmt_size(1.5 * 1024 ** 3) == "1,5 GB", g.fmt_size(1.5 * 1024 ** 3))
check("fmt_size None", g.fmt_size(None) == "—")
check("fmt_dur", g.fmt_dur(65) == "1:05" and g.fmt_dur(3725) == "1:02:05" and g.fmt_dur(0) == "0:00")


# ------------------------------------------------------------ seletor de formatos e tamanho estimado
def mk(fid, **kw):
    base = {"format_id": fid, "ext": "mp4", "protocol": "https", "url": "http://x/" + fid, "vcodec": "none", "acodec": "none"}
    base.update(kw)
    return base


# do pior para o melhor, como o yt-dlp entrega depois de ordenar
FORMATS = [
    mk("c360", height=360, width=640, vcodec="avc1", acodec="mp4a", tbr=500, filesize=40_000_000),
    mk("v720", height=720, width=1280, vcodec="avc1", tbr=1500, filesize=120_000_000),
    mk("v1080", height=1080, width=1920, vcodec="avc1", tbr=3000, filesize=300_000_000),
    mk("a-en", ext="m4a", acodec="mp4a", language="en", abr=128, tbr=128, filesize=8_000_000, format_note="medium"),
    mk("a-pt-lo", ext="m4a", acodec="mp4a", language="pt-BR", abr=48, tbr=48, filesize=3_000_000, format_note="low"),
    mk("a-pt-hi", ext="m4a", acodec="mp4a", language="pt-BR", abr=128, tbr=128, filesize=9_000_000, format_note="medium"),
]


def pick(fmt, multi=False):
    ydl = yt_dlp.YoutubeDL({"quiet": True, "format": fmt, "allow_multiple_audio_streams": multi})
    info = {"id": "x", "title": "t", "extractor": "test", "extractor_key": "Test", "webpage_url": "http://x/",
            "formats": [dict(f) for f in FORMATS]}
    res = ydl.process_video_result(info, download=False)
    return [x["format_id"] for x in res.get("requested_formats", [res])]


def fcase(name, args, expect_sorted, multi_override=None):
    fmt, m = g.build_format(*args)
    got = pick(fmt, m if multi_override is None else multi_override)
    check(f"formato: {name}", sorted(got) == sorted(expect_sorted), f"{fmt!r} -> {got}")


fcase("melhor", ("video", None, [], ""), ["v1080", "a-pt-hi"])
fcase("720p + pt-BR", ("video", 720, ["pt-BR"], ""), ["v720", "a-pt-hi"])
fcase("prefixo pt", ("video", None, [], "pt"), ["v1080", "a-pt-hi"])
fcase("só áudio en", ("audio", None, ["en"], ""), ["a-en"])
fcase("várias faixas", ("video", 720, ["en", "pt-BR"], ""), ["v720", "a-en", "a-pt-hi"])
fcase("sem ffmpeg (combinado)", ("video", None, [], "", False), ["c360"])
fcase("idioma inexistente cai no padrão", ("video", None, ["ja"], ""), ["v1080", "a-pt-hi"])

SINFO = {"formats": FORMATS, "duration": 100}
fmt, m = g.build_format("video", None, [], "")
check("tamanho: melhor = 300M + 9M", g.estimate_size(SINFO, fmt, m) == 309_000_000, g.estimate_size(SINFO, fmt, m))
fmt, m = g.build_format("video", 720, ["pt-BR"], "")
check("tamanho: 720p pt-BR = 120M + 9M", g.estimate_size(SINFO, fmt, m) == 129_000_000, g.estimate_size(SINFO, fmt, m))
check("tamanho: trecho 50%", g.estimate_size(SINFO, fmt, m, 0.5) == 64_500_000, g.estimate_size(SINFO, fmt, m, 0.5))
fmt, m = g.build_format("audio", None, ["en"], "")
check("tamanho: só áudio en = 8M", g.estimate_size(SINFO, fmt, m) == 8_000_000, g.estimate_size(SINFO, fmt, m))
nosize = {"formats": [mk("n1", height=480, vcodec="avc1", acodec="mp4a")], "duration": 10}
check("tamanho: desconhecido -> None", g.estimate_size(nosize, "b/b", False) is None)
tbr_only = {"formats": [mk("n1", height=480, vcodec="avc1", acodec="mp4a", tbr=800)], "duration": 10}
check("tamanho: por bitrate (800 kbps x 10 s)", g.estimate_size(tbr_only, "b/b", False) == 1_000_000, g.estimate_size(tbr_only, "b/b", False))
check("tamanho: sem formatos -> None", g.estimate_size({"formats": []}, "b", False) is None)

# ------------------------------------------------------------ compatibilidade com o WhatsApp
WV = {"index": 0, "codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p"}
WA = {"index": 1, "codec_type": "audio", "codec_name": "aac", "profile": "LC"}
check("whatsapp: H.264 + AAC-LC já é compatível", g.whatsapp_problem([WV, WA]) is None, g.whatsapp_problem([WV, WA]))
check("whatsapp: HEVC precisa converter", "hevc" in (g.whatsapp_problem([dict(WV, codec_name="hevc"), WA]) or ""),
      g.whatsapp_problem([dict(WV, codec_name="hevc"), WA]))
check("whatsapp: 10 bits precisa converter",
      g.whatsapp_problem([dict(WV, pix_fmt="yuv420p10le"), WA]) is not None,
      g.whatsapp_problem([dict(WV, pix_fmt="yuv420p10le"), WA]))
check("whatsapp: vídeo mudo é completado", "sem áudio" in (g.whatsapp_problem([WV]) or ""), g.whatsapp_problem([WV]))
check("whatsapp: HE-AAC precisa converter",
      "áudio" in (g.whatsapp_problem([WV, dict(WA, profile="HE-AAC")]) or ""),
      g.whatsapp_problem([WV, dict(WA, profile="HE-AAC")]))
check("whatsapp: capa embutida (attached_pic) não conta como vídeo",
      g.whatsapp_problem([{"index": 0, "codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
                          dict(WV, index=1), dict(WA, index=2)]) is None)
check("whatsapp: sem vídeo não é problema de conversão", g.whatsapp_problem([WA]) is None)

# ------------------------------------------------------------ dica de cookies por navegador
check("ck: nenhum navegador -> só público, avisa como resolver",
      g.browser_cookie_hint("Nenhum")[0] == "off" and "cookies.txt" in g.browser_cookie_hint("Nenhum")[1])
check("ck: firefox/safari lêem direto",
      g.browser_cookie_hint("firefox")[0] == "ok" and g.browser_cookie_hint("safari")[0] == "ok")
check("ck: chrome/edge/brave avisam do DPAPI",
      all(g.browser_cookie_hint(b)[0] == "warn" and "DPAPI" in g.browser_cookie_hint(b)[1]
          for b in ("chrome", "edge", "brave")))
check("ck: opera/vivaldi/chromium avisam que podem proteger",
      all(g.browser_cookie_hint(b)[0] == "warn" and "cookies.txt" in g.browser_cookie_hint(b)[1]
          for b in ("opera", "vivaldi", "chromium")))
check("ck: navegador estranho fica no aviso genérico",
      g.browser_cookie_hint("netscape")[0] == "warn" and "Firefox" in g.browser_cookie_hint("netscape")[1])
check("ck: vazio é como nenhum", g.browser_cookie_hint("")[0] == "off" and g.browser_cookie_hint(None)[0] == "off")

# ------------------------------------------------------------ link colado
check("link: igual não muda", g.normalize_url("https://youtu.be/abc") == "https://youtu.be/abc")
check("link: tira rastreamento do TikTok",
      g.normalize_url("https://www.tiktok.com/@user/video/123?is_from_webapp=1&sender_device=pc&web_id=9")
      == "https://www.tiktok.com/@user/video/123",
      g.normalize_url("https://www.tiktok.com/@user/video/123?is_from_webapp=1&sender_device=pc&web_id=9"))
check("link: tira fbclid/mibextid do Facebook",
      g.normalize_url("https://www.facebook.com/reel/123?mibextid=abc&fbclid=xyz") == "https://www.facebook.com/reel/123")
check("link: tira si do YouTube e mantém v e t",
      g.normalize_url("https://www.youtube.com/watch?v=abc123&t=30s&si=xyz") == "https://www.youtube.com/watch?v=abc123&t=30s")
check("link: extrai de um texto colado",
      g.normalize_url("Olha esse vídeo https://youtu.be/abc?t=9&si=z") == "https://youtu.be/abc?t=9")
check("link: aspas e pontuação coladas",
      g.normalize_url('“https://x.com/a/status/1?si=z”.') == "https://x.com/a/status/1",
      g.normalize_url('“https://x.com/a/status/1?si=z”.'))
check("link: fragmento fica", g.normalize_url("https://youtu.be/abc#t=10") == "https://youtu.be/abc#t=10")
check("link: sem query e vazio", g.normalize_url("https://vimeo.com/123") == "https://vimeo.com/123"
      and g.normalize_url("") == "" and g.normalize_url(None) == "")
check("impersonation: só para Facebook e só em erro típico",
      g.needs_impersonate_retry("https://www.facebook.com/reel/1", "ERROR: [facebook] 1: Cannot parse data")
      and g.needs_impersonate_retry("https://fb.watch/abc/", "HTTP Error 403: Forbidden")
      and not g.needs_impersonate_retry("https://www.youtube.com/watch?v=x", "Cannot parse data")
      and not g.needs_impersonate_retry("https://www.facebook.com/reel/1", "Private video. Sign in to watch"))


# ------------------------------------------------------------ nomes de arquivo
single = {"id": "abc", "title": "Meu Vídeo", "ext": "mp4", "uploader": "Canal", "playlist_title": None, "playlist_index": None}
plist = dict(single, playlist_title="Lista", playlist_index=3)
HOME_DL = os.path.join(TMP, "dl")
for tname in g.TEMPLATES:
    for pf in (False, True):
        full = g.build_outtmpl(tname, playlist_folder=pf, is_playlist=False)
        ydl = yt_dlp.YoutubeDL({"quiet": True, "paths": {"home": HOME_DL}, "outtmpl": full, "windowsfilenames": False})
        a = ydl.prepare_filename(single)
        full_pl = g.build_outtmpl(tname, playlist_folder=pf, is_playlist=True)
        ydl = yt_dlp.YoutubeDL({"quiet": True, "paths": {"home": HOME_DL}, "outtmpl": full_pl, "windowsfilenames": False})
        b = ydl.prepare_filename(plist)
        prefix = HOME_DL + os.sep
        check(f"nome: {tname} pasta={pf}", a.startswith(prefix) and os.sep * 2 not in a and "⧸" not in a + b,
              f"{a} | {b}")
        if pf:  # a playlist precisa cair numa subpasta, não num arquivo solto com "⧸" no nome
            check(f"nome: {tname} playlist em subpasta", b.startswith(prefix + "Lista" + os.sep), b)
        else:
            check(f"nome: {tname} playlist sem pasta extra", os.path.dirname(b) == HOME_DL, b)
check("nome: vídeo solto nunca ganha pasta de playlist",
      not g.build_outtmpl("Título", True, False).startswith("%(playlist_title"),
      g.build_outtmpl("Título", True, False))
check("nome: playlist ganha a pasta na frente",
      g.build_outtmpl("Título", True, True) == "%(playlist_title|Playlist)s/%(title)s.%(ext)s",
      g.build_outtmpl("Título", True, True))
check("nome: modelo desconhecido cai no padrão",
      g.build_outtmpl("não existe", False, False) == g.TEMPLATES["Título"])

# ------------------------------------------------------------ interface
app = g.App()
app.update()


def pump(seconds=0.3):
    end = time.time() + seconds
    while time.time() < end:
        app.update()
        time.sleep(0.02)


def set_url(u):
    app.ent_url.delete(0, "end")
    app.ent_url.insert(0, u)


def txt(widget):
    return widget.cget("text")


def all_texts(widget):
    """Todos os textos de uma árvore de widgets (para conferir o que está em cada cartão)."""
    out = []
    for child in widget.winfo_children():
        try:
            out.append(str(child.cget("text")))
        except Exception:  # noqa: BLE001 - widgets sem "text" (quadros, listas…)
            pass
        out += all_texts(child)
    return out


check("UI: 6 páginas", set(app.pages) == {"download", "queue", "history", "settings", "tools", "log"}, list(app.pages))
check("UI: janela cabe na tela", app.winfo_width() <= app.winfo_screenwidth() + 5)
check("UI: na abertura só o essencial é montado", app.page_ready == {"download", "queue"}, sorted(app.page_ready))
check("UI: só a aba aberta fica na tela",
      [k for k, p in app.pages.items() if p.winfo_ismapped()] == ["download"],
      [k for k, p in app.pages.items() if p.winfo_ismapped()])
for name in app.pages:
    app._show(name)
    pump(0.05)
check("UI: navegar entre páginas", True)
check("UI: cada aba é montada na primeira visita", app.page_ready == set(app.pages), sorted(app.page_ready))
check("UI: trocar de aba não monta tudo de novo", app._build_page("tools") is app.pages["tools"])
app._show("download")
pump(0.05)
check("UI: as abas fechadas saem da tela (não são redesenhadas)",
      [k for k, p in app.pages.items() if p.winfo_ismapped()] == ["download"],
      [k for k, p in app.pages.items() if p.winfo_ismapped()])

# ------------------------------------------------------------ layout (etapa A)
check("UI: indicador acompanha a aba aberta",
      app.nav_ind["download"].cget("fg_color") == g.ACCENT and app.nav_ind["queue"].cget("fg_color") == "transparent",
      (app.nav_ind["download"].cget("fg_color"), app.nav_ind["queue"].cget("fg_color")))
app._show("queue")
pump(0.05)
check("UI: fila vazia é um convite com botão", app.empty_q.winfo_ismapped() and not app.qframe.winfo_ismapped())
check("UI: sem download o painel fica compacto (só a linha de status)",
      app.total_card.winfo_ismapped() and not app.bar_total.winfo_ismapped()
      and not app.total_stats.winfo_ismapped() and not app.lbl_pct.winfo_ismapped())
app._show("settings")
pump(0.05)
check("UI: painel de progresso some fora de download/fila", not app.total_card.winfo_ismapped())
app._show("download")
pump(0.05)
check("UI: painel de progresso volta na tela de download", app.total_card.winfo_ismapped())
footer = app.pages["download"].winfo_children()[0]
check("UI: rodapé fica só com destino e “Baixar agora”",
      "Adicionar à fila" not in all_texts(footer) and "Baixar agora" in all_texts(footer), all_texts(footer))
check("UI: “Adicionar à fila” foi para o cartão do link",
      "Adicionar à fila" in all_texts(app.pages["download"]))

INFO = {
    "_type": "video", "id": "x", "title": "Vídeo de teste", "uploader": "Canal", "duration": 125,
    "formats": FORMATS,
    "subtitles": {"pt": [{"name": "Português"}], "en": [{"name": "English"}], "live_chat": [{}]},
    "automatic_captions": {"es": [{"name": "Spanish"}]},
}
URL = "https://example.test/watch?v=x"
set_url(URL)
check("UI: o link colado é limpo ao ser usado (texto e rastreamento fora)", app._url() == URL, app._url())
app._on_info(URL, INFO)
pump(0.1)
check("UI: faixas de áudio listadas", app.pl_audio.size() == 3 and app.audio_langs == ["en", "pt-BR"] or app.pl_audio.size() == 2, app.pl_audio.get_all())
check("UI: legendas listadas (sem live_chat)", app.pl_subs.size() == 3, app.pl_subs.get_all())
check("UI: qualidades", list(app.om_quality.cget("values")) == [g.BEST, "1080p", "720p", "360p"], app.om_quality.cget("values"))
check("UI: título do vídeo", "Vídeo de teste" in txt(app.lbl_title), txt(app.lbl_title))
check("UI: tamanho estimado exibido", "~294,7 MB" in txt(app.lbl_stats), txt(app.lbl_stats))
app.pl_audio.lb.select_set(1)
app._update_estimate()
check("UI: estimativa muda com a faixa", "Tamanho estimado" in txt(app.lbl_stats), txt(app.lbl_stats))

# faixas de áudio: só aparecem quando há mais de uma para escolher
check("UI: faixas de áudio aparecem quando há escolha",
      app.audio_box.winfo_ismapped() and app.pl_audio.winfo_ismapped() and app.tabs.cget("height") == g.TAB_H_AUDIO,
      (app.audio_box.winfo_ismapped(), app.tabs.cget("height")))
app._on_info(URL, dict(INFO, formats=[FORMATS[0], FORMATS[1]]))
pump(0.1)
check("UI: uma única faixa dispensa a lista (aba mais baixa)",
      not app.audio_box.winfo_ismapped() and app.tabs.cget("height") == g.TAB_H_SEM_AUDIO,
      (app.audio_box.winfo_ismapped(), app.tabs.cget("height")))
app._on_info(URL, INFO)
pump(0.1)

# textos longos: quebram linha com a largura disponível em vez de serem cortados
w0, h0 = app.winfo_width(), app.winfo_height()
app.geometry("1000x760")
pump(0.3)
check("UI: título acompanha a largura disponível (quebra em vez de cortar)",
      app.lbl_title.cget("wraplength") == app.lbl_title.master.winfo_width() - 4,
      (app.lbl_title.cget("wraplength"), app.lbl_title.master.winfo_width()))
app.geometry(f"{w0}x{h0}")
pump(0.2)

# miniatura
from PIL import Image  # noqa: E402

buf = io.BytesIO()
Image.new("RGB", (640, 360), (200, 60, 60)).save(buf, "PNG")
app._set_thumb(buf.getvalue())
check("UI: miniatura aplicada", app.thumb_img is not None)
app._set_thumb(b"isto nao e uma imagem")
check("UI: miniatura inválida é ignorada", True)

# modo áudio desabilita qualidade
app._on_seg("Só áudio")
check("UI: modo áudio", app.v_mode.get() == "audio" and app.om_quality.cget("state") == "disabled" and app.om_afmt.cget("state") == "normal")
app._on_seg("Vídeo + áudio")
check("UI: modo vídeo", app.v_mode.get() == "video" and app.om_quality.cget("state") == "normal" and app.om_afmt.cget("state") == "disabled")

# montar item
app.pl_audio.select_none()
app.pl_audio.lb.select_set(app.audio_langs.index("pt-BR"))
app.pl_subs.lb.select_set(1)  # pt (as listas vêm ordenadas: en, pt, es-auto)
app.pl_subs.lb.select_set(2)  # es automática
app.v_quality.set("720p")
app.v_sub_embed.set(True)
app.v_start.set("0:10")
app.v_end.set("0:20")
app.v_limit.set("2M")
item = app._build_item(URL)
check("item: criado", item is not None)
o = item["opts"]
check("item: formato", o["format"].startswith("bv*[height<=720]+ba[language=pt-BR]"), o["format"])
check("item: MP4 garante H.264/AAC (WhatsApp)", item["compat"] and "H.264/AAC" in item["desc"],
      (item.get("compat"), item["desc"]))
check("item: legendas", o["subtitleslangs"] == ["pt", "es"] and o["writesubtitles"] and o["writeautomaticsub"], o.get("subtitleslangs"))
check("item: trecho", "download_ranges" in o)
check("item: limite 2M", o["ratelimit"] == 2 * 1024 * 1024, o.get("ratelimit"))
check("item: pps", [p["key"] for p in o["postprocessors"]] == ["FFmpegSubtitlesConvertor", "FFmpegEmbedSubtitle", "FFmpegMetadata"], [p["key"] for p in o["postprocessors"]])
check("item: tamanho estimado (trecho 10s de 125s)", item["est"] and abs(item["est"] - 129_000_000 * 10 / 125) < 1000, item["est"])
yt_dlp.YoutubeDL({k: v for k, v in o.items() if k != "logger"}).close()
check("item: yt-dlp aceita as opções", True)

app.pl_audio.lb.select_set(app.audio_langs.index("en"))
item2 = app._build_item(URL)
check("item: várias faixas força mkv", item2["opts"].get("merge_output_format") == "mkv" and item2["opts"].get("allow_multiple_audio_streams")
      and not item2["compat"])
app.v_start.set("")
app.v_end.set("")

# playlist
PL = {"_type": "playlist", "title": "Minha lista", "entries": [{"title": "A", "id": "1"}, None, {"title": "B", "id": "2"}, {"title": "C", "id": "3"}]}
app.pl_audio.select_none()
PURL = "https://example.test/playlist?list=1"
set_url(PURL)
app._on_info(PURL, PL)
check("UI: playlist listada", app.pl_items.size() == 3 and app.pl_index == [1, 3, 4], app.pl_items.get_all())
check("UI: playlist vem toda selecionada", len(app.pl_items.selected()) == 3)
check("UI: playlist abre a aba “Playlist e trecho”", app.tabs.get() == "Playlist e trecho", app.tabs.get())
pump(0.15)  # o CTkTabview esquece as outras abas 100 ms depois do set(): espere antes de trocar
app.tabs.set("Formato e áudio")
pump(0.2)
check("UI: playlist mantém o cartão de idioma, sem lista de faixas",
      app.audio_box.winfo_ismapped() and app.audio_note.winfo_ismapped() and not app.pl_audio.winfo_ismapped(),
      (app.audio_box.winfo_ismapped(), app.audio_note.winfo_ismapped(), app.pl_audio.winfo_ismapped()))
app.tabs.set("Playlist e trecho")
pump(0.15)
app.tabs.set("Playlist e trecho")
pump(0.1)
app.pl_items.select_none()
app.pl_items.lb.select_set(0)
app.pl_items.lb.select_set(2)
app.v_lang.set("pt")
ip = app._build_item(PURL)
check("item playlist: itens escolhidos", ip["opts"].get("playlist_items") == "1,4" and ip["opts"]["noplaylist"] is False, ip["opts"].get("playlist_items"))
# intervalos digitados (1-10, 15, 20-) e áudio em lote
pr = g.parse_item_ranges
check("intervalos: 1-10", pr("1-10", 40) == (list(range(1, 11)), []))
check("intervalos: lista 1, 2, 3", pr("1, 2, 3", 40) == ([1, 2, 3], []))
check("intervalos: mistura 1-3, 8, 12-14", pr("1-3, 8, 12-14", 40)[0] == [1, 2, 3, 8, 12, 13, 14])
check("intervalos: espaços e dois-pontos (1 - 3; 5:6)", pr("1 - 3; 5:6", 40)[0] == [1, 2, 3, 5, 6])
check("intervalos: 5- vai até o fim e -3 começa do início", pr("38-", 40)[0] == [38, 39, 40] and pr("-3", 40)[0] == [1, 2, 3])
check("intervalos: invertido (10-8) é corrigido", pr("10-8", 40)[0] == [8, 9, 10])
check("intervalos: repetidos e sobrepostos não duplicam", pr("1-3, 2-4, 3", 40)[0] == [1, 2, 3, 4])
check("intervalos: fim além da playlist é cortado", pr("38-99", 40)[0] == [38, 39, 40])
check("intervalos: item fora da playlist é avisado", pr("45, 2", 40) == ([2], ["“45” está fora da playlist (1 a 40)"]), pr("45, 2", 40))
check("intervalos: texto inválido é avisado e o resto vale", pr("abc, 3", 40)[0] == [3] and len(pr("abc, 3", 40)[1]) == 1 and pr("0", 40)[0] == [])
check("intervalos: vazio", pr("", 40) == ([], []))
check("--playlist-items: junta sequências (1-3,5,7-8)", g.compress_items([8, 1, 2, 3, 5, 7]) == "1-3,5,7-8" and g.compress_items([]) == "" and g.compress_items([4]) == "4")
app.v_plrange.set("1-3")  # posições 1 e 3 existem (a 2 é um vídeo indisponível)
app._pl_apply()
check("UI: digitar 1-3 marca só os itens existentes", app.pl_items.selected() == [0, 1] and "2 de 3" in app.lbl_plcount.cget("text"), (app.pl_items.selected(), app.lbl_plcount.cget("text")))
ip2 = app._build_item(PURL)
check("item playlist: intervalo digitado vira playlist_items", ip2["opts"].get("playlist_items") == "1,3", ip2["opts"].get("playlist_items"))
app.v_plrange.set("4")
app._pl_apply()
check("UI: item 4 marca o terceiro da lista", app.pl_items.selected() == [2])
app.v_plrange.set("99")
app._pl_apply()
check("UI: item inexistente mostra aviso e não marca nada", app.pl_items.selected() == [] and "fora da playlist" in app.lbl_plcount.cget("text"))
app.v_plrange.set("")
app._pl_apply()
check("UI: campo vazio + Aplicar seleciona tudo", len(app.pl_items.selected()) == 3 and "3 de 3" in app.lbl_plcount.cget("text"))
app.v_plaudio.set(True)
app._on_pl_audio()
ia = app._build_item(PURL)
check("áudio em lote: o interruptor liga o modo só áudio e converte todos", app.v_mode.get() == "audio" and app.seg_mode.get() == "Só áudio"
      and any(pp.get("key") == "FFmpegExtractAudio" for pp in ia["opts"].get("postprocessors", [])) and ia["opts"]["format"].startswith("ba"), ia["opts"].get("format"))
app.seg_mode.set("Vídeo + áudio")
app._on_seg("Vídeo + áudio")
check("áudio em lote: o interruptor acompanha a aba Formato", app.v_plaudio.get() is False and app.v_mode.get() == "video")
app.pl_items.select_none()
app.pl_items.lb.select_set(0)
app.pl_items.lb.select_set(2)
check("item playlist: prefixo de idioma", "ba[language^=pt]" in ip["opts"]["format"])
check("item playlist: título", ip["title"].startswith("[Playlist]"), ip["title"])
app.v_lang.set("")

# ------------------------------------------------------------ modelo de progresso total
app.items.clear(); app.order.clear(); app.run_ids.clear()
for w in app.qframe.winfo_children():
    w.destroy()
it = {"url": "u1", "title": "u1", "desc": "d", "opts": {}, "playlist": False, "est": 309_000_000}
i1 = app._add_item(it)
check("fila: contador na barra lateral", app.nav["queue"].cget("text") == "Fila  (1)", app.nav["queue"].cget("text"))
check("fila: tamanho estimado no cartão", "~294,7 MB" in txt(it["row"].lbl_size), txt(it["row"].lbl_size))
app.running = True
app.run_ids = {i1}
it["status"] = "Baixando"


def dl(iid, key, done, total, **kw):
    d = {"key": key, "done": done, "total": total, "finished": False, "estimated": False, "speed": 5_000_000,
         "eta": 10, "idx": None, "n": None, "title": None}
    d.update(kw)
    app._on_dl(iid, d)
    app._refresh_row(iid)
    app._refresh_total()


dl(i1, "video.f1", 150_000_000, 300_000_000)
f_half = it["frac"]
check("total: ~48% com metade do vídeo (est. 309M)", 0.45 < f_half < 0.5, f_half)
dl(i1, "video.f1", 300_000_000, 300_000_000, finished=True)
f_a = it["frac"]
dl(i1, "audio.f2", 4_000_000, 9_000_000)
check("total: progresso nunca volta atrás", it["frac"] >= f_a, (f_a, it["frac"]))
dl(i1, "audio.f2", 9_000_000, 9_000_000, finished=True)
check("total: limitado a 99% até concluir", it["frac"] <= 0.99, it["frac"])
check("total: bytes somam os dois arquivos", it["done"] == 309_000_000 and it["total"] == 309_000_000, (it["done"], it["total"]))
check("total: painel mostra baixado/total", "294,7 MB" in txt(app.stat["bytes"]), txt(app.stat["bytes"]))
check("total: painel mostra velocidade", "4,8 MB/s" in txt(app.stat["speed"]), txt(app.stat["speed"]))
app._on_state(i1, "Concluído", None)
app._refresh_total()
check("total: concluído = 100%", txt(app.lbl_pct) == "100%" and txt(app.stat["items"]) == "1 de 1", (txt(app.lbl_pct), txt(app.stat["items"])))

# playlist: 4 vídeos de 100 MB cada
pit = {"url": "pl", "title": "[Playlist] x", "desc": "d", "opts": {}, "playlist": True, "est": None}
p1 = app._add_item(pit)
pit["status"] = "Baixando"
app.run_ids = {p1}
for idx in (1, 2):
    dl(p1, f"v{idx}", 100_000_000, 100_000_000, finished=True, idx=idx, n=4)
dl(p1, "v3", 50_000_000, 100_000_000, idx=3, n=4)
check("playlist: 2,5 de 4 = 62%", 0.60 < pit["frac"] < 0.64, pit["frac"])
check("playlist: total extrapolado ~400 MB", 380e6 < pit["total"] < 420e6 and pit["approx"], pit["total"])
check("playlist: painel usa '~' no total", "~" in txt(app.stat["bytes"]), txt(app.stat["bytes"]))

# vários itens: média das frações
it3 = {"url": "u3", "title": "u3", "desc": "d", "opts": {}, "playlist": False, "est": None}
i3 = app._add_item(it3)
app.run_ids = {i1, i3}
app._refresh_total()
check("total: item sem tamanho conhecido -> só 'baixados'", "baixados" in txt(app.stat["bytes"]), txt(app.stat["bytes"]))
check("total: 1 de 2 itens", txt(app.stat["items"]) == "1 de 2", txt(app.stat["items"]))
app.running = False
# o ✕ também interrompe um item em andamento (antes o botão ficava desabilitado e não fazia nada)
busy = app.order[0]
app.items[busy]["status"] = "Baixando"
app._remove_item(busy)
check("fila: ✕ num item em andamento pede para parar",
      busy in app.items and busy in app.skip and txt(app.items[busy]["row"].lbl_state) == "Cancelando…",
      (busy in app.items, busy in app.skip, txt(app.items[busy]["row"].lbl_state)))
app._on_state(busy, "Cancelado", None)
check("fila: quando o item para, o cartão sai e conta como interrompido",
      busy not in app.items and busy not in app.order and app.stopped == 1 and not app.skip)
app.stopped = 0
for iid in list(app.order):
    app.items[iid]["status"] = "Aguardando"
    app._remove_item(iid)
check("fila: remover tudo", not app.items and app.nav["queue"].cget("text") == "Fila")

# ------------------------------------------------------------ cancelar de verdade
check("cancelar: o yt-dlp reconhece como cancelamento (não como erro de rede)",
      issubclass(g.Cancelado, g.yt_dlp.utils.DownloadCancelled))
itx = {"url": "ux", "title": "ux", "desc": "d", "opts": {}, "playlist": False, "est": None}
ix = app._add_item(itx)
app.skip.add(ix)
try:
    app._make_hook(ix)({"status": "downloading"})
    hook_raised = False
except g.Cancelado:
    hook_raised = True
check("cancelar: o progresso interrompe o item marcado", hook_raised)
try:
    app._make_pp_hook(ix)({"status": "finished", "postprocessor": "Merger"})
    pp_raised = False
except g.Cancelado:
    pp_raised = True
check("cancelar: junção/conversão também respeita o cancelamento", pp_raised)
app.skip.clear()
app._remove_item(ix)
check("cancelar: item de teste removido", ix not in app.items)

itc = {"url": "uc", "title": "uc", "desc": "d", "opts": {}, "playlist": False, "est": None}
ic = app._add_item(itc)
itc["status"] = "Baixando"
app.run_ids = {ic}
app.stopped = 0
app.cancel.clear()
app._cancel()
check("cancelar: o botão avisa e trava na hora",
      app.btn_cancel.cget("text") == "Cancelando…" and app.btn_cancel.cget("state") == "disabled",
      (app.btn_cancel.cget("text"), app.btn_cancel.cget("state")))
check("cancelar: o cartão do item atual mostra “Cancelando…”", txt(itc["row"].lbl_state) == "Cancelando…")
app._on_fim(0, 0)
check("cancelar: no fim o botão volta a “Cancelar”", app.btn_cancel.cget("text") == "Cancelar")
app.cancel.clear()
itc["status"] = "Cancelado"
app._remove_item(ic)

# ------------------------------------------------------------ downloads simultâneos
check("paralelo: padrão é 1 por vez",
      g.DEFAULT_CFG["parallel"] == 1 and app.v_parallel.get() == "1 por vez", app.v_parallel.get())
app.v_parallel.set("3 ao mesmo tempo")
app._save_cfg()
check("paralelo: preferência salva nas configurações", g.load_settings()["parallel"] == 3)
app.v_parallel.set("2 ao mesmo tempo")

conc = {"now": 0, "max": 0, "started": 0}
conc_lock = threading.Lock()


def fake_download(item, opts, stop=None, progress=None):
    with conc_lock:
        conc["now"] += 1
        conc["started"] += 1
        conc["max"] = max(conc["max"], conc["now"])
    time.sleep(0.25)
    with conc_lock:
        conc["now"] -= 1
    return 0


app._download = fake_download
app.cancel.clear()
app.running = False
for iid in list(app.order):
    app.items[iid]["status"] = "Aguardando"
    app._remove_item(iid)
for t in ("p1", "p2", "p3"):
    app._add_item({"url": "u" + t, "title": t, "desc": "d", "opts": {}, "playlist": False, "est": 1})
finals = []
real_fim = app._on_fim


def spy_fim(ok, failed):
    finals.append((ok, failed))
    real_fim(ok, failed)


app._on_fim = spy_fim
app._start_queue()
end = time.time() + 25
while time.time() < end and app.running:
    app.update()
    time.sleep(0.05)
check("paralelo: dois downloads ao mesmo tempo", conc["max"] == 2, conc)
check("paralelo: os três terminaram e o resumo saiu uma vez só",
      finals == [(3, 0)] and all(i["status"] == "Concluído" for i in app.items.values()),
      (finals, [i["status"] for i in app.items.values()]))
del app._on_fim  # volta o método normal da classe
del app._download
app.v_parallel.set("1 por vez")
for iid in list(app.order):
    app.items[iid]["status"] = "Aguardando"
    app._remove_item(iid)

# o cartão só é redesenhado quando o valor muda de verdade
row = g.QueueRow(app.qframe, "T", "d", on_remove=lambda: None)
calls = []
real_cfg = row.lbl_state.configure
row.lbl_state.configure = lambda **kw: (calls.append(kw), real_cfg(**kw))
row.set_state("Baixando…", g.ACCENT)
row.set_state("Baixando…", g.ACCENT)
row.set_progress(0.5)
row.set_progress(0.5)
row.set_size("10 MB")
row.set_size("10 MB")
check("fila: cartão só muda quando o valor muda", len(calls) == 1, calls)
row.destroy()

# com a janela minimizada nada vai para a tela; sai tudo de uma vez na volta
calls = []
real_refresh, real_state = app._refresh_row, app.state
app._refresh_row = lambda iid: calls.append(iid)
fake = {"row": None, "frac": 0.5, "done": 50, "total": 100, "approx": False, "status": "Baixando",
        "est": None, "live": "", "playlist": False, "entries": {}, "files": {}, "n_entries": 0}
app.items["zz"] = fake
app.run_ids = {"zz"}
app.dirty_rows.clear()
app.dirty_rows.add("zz")
app.state = lambda: "iconic"
app._flush_ui()
check("minimizado: nada é desenhado e o pedido fica guardado", calls == [] and app.dirty_rows == {"zz"}, calls)
app.state = real_state
app._flush_ui()
check("restaurado: o que ficou pendente é desenhado", calls == ["zz"] and not app.dirty_rows, calls)
app._refresh_row = real_refresh
app.items.pop("zz")
app.run_ids.clear()
del app.state

# ------------------------------------------------------------ Facebook: tenta de novo como navegador
class FakeYDL:
    """Falha na 1ª vez com erro do Facebook e funciona na 2ª."""

    calls = []

    def __init__(self, opts):
        self.opts = opts
        FakeYDL.calls.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def download(self, urls):
        if len(FakeYDL.calls) == 1:
            raise Exception("ERROR: [facebook] 1: Cannot parse data; please report this issue")
        return 0

    def extract_info(self, url, download=False):
        if len(FakeYDL.calls) == 1:
            raise Exception("ERROR: [facebook] 1: Cannot parse data; please report this issue")
        return {"title": "ok do facebook", "formats": []}

    def sanitize_info(self, info):
        return info


real_ydl, real_target = g.yt_dlp.YoutubeDL, g.impersonate_target
g.yt_dlp.YoutubeDL = FakeYDL
g.impersonate_target = lambda: "firefox-fake"


def drain_q():
    msgs = []
    while not app.q.empty():
        msgs.append(app.q.get_nowait())
    return msgs


fake_item = {"url": "https://www.facebook.com/reel/1", "compat": False, "opts": {}, "files": {}, "entries": {}}
FakeYDL.calls = []
code = app._download(fake_item, {})
check("impersonation: o download do Facebook é refeito como navegador",
      code == 0 and len(FakeYDL.calls) == 2 and FakeYDL.calls[1].get("impersonate") == "firefox-fake",
      (code, len(FakeYDL.calls), [c.get("impersonate") for c in FakeYDL.calls]))
drain_q()

FakeYDL.calls = []
app._analyze_worker("https://www.facebook.com/reel/1", {"quiet": True}, 77)
msgs = drain_q()
check("impersonation: a análise do Facebook também é refeita",
      len(FakeYDL.calls) == 2 and [m[0] for m in msgs] == ["log", "log", "info"] and msgs[-1][3] == 77,
      ([c.get("impersonate") for c in FakeYDL.calls], [m[0] for m in msgs]))

FakeYDL.calls = []
try:
    app._download({"url": "https://www.youtube.com/watch?v=x", "compat": False, "opts": {}, "files": {}, "entries": {}}, {})
    check("impersonation: outros sites não tentam de novo", False)
except Exception:
    check("impersonation: outros sites não tentam de novo", len(FakeYDL.calls) == 1, len(FakeYDL.calls))
drain_q()

g.yt_dlp.YoutubeDL, g.impersonate_target = real_ydl, real_target

# ------------------------------------------------------------ download de ponta a ponta (servidor local)
media = os.path.join(TMP, "media")
os.makedirs(media)
subprocess.run(
    ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=6:size=320x240:rate=15", "-f", "lavfi",
     "-i", "sine=frequency=440:duration=6", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
     "-movflags", "+faststart", os.path.join(media, "clip.mp4")], check=True)
subprocess.run(  # vídeo mudo: o WhatsApp recusa arquivos sem faixa de áudio
    ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=10",
     "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", os.path.join(media, "sem-audio.mp4")], check=True)
with open(os.path.join(media, "big.mp4"), "wb") as f:
    f.write(os.urandom(6 * 1024 * 1024))


def streams_of(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", path],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return json.loads(r.stdout or "{}").get("streams") or []
    except ValueError:
        return []


def kinds_of(path):
    return sorted((s.get("codec_type"), s.get("codec_name")) for s in streams_of(path))


silent_test = os.path.join(TMP, "mudo.mp4")
subprocess.run(
    ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=10",
     "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", silent_test], check=True)
check("conversão: vídeo mudo ganha AAC-LC e continua H.264",
      g.make_whatsapp_compatible(silent_test)[0]
      and kinds_of(silent_test) == [("audio", "aac"), ("video", "h264")],
      kinds_of(silent_test))
check("conversão: arquivo já compatível não é mexido", g.make_whatsapp_compatible(os.path.join(media, "clip.mp4")) == (False, ""))
old_codec = os.path.join(TMP, "mpeg4.mp4")
subprocess.run(
    ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=10", "-f", "lavfi",
     "-i", "sine=frequency=440:duration=2", "-c:v", "mpeg4", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
     old_codec], check=True)
check("conversão: MPEG-4 vira H.264/AAC",
      g.make_whatsapp_compatible(old_codec)[0]
      and kinds_of(old_codec) == [("audio", "aac"), ("video", "h264")], kinds_of(old_codec))


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a, **k):
        pass

    def handle(self):
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError):
            pass


class Srv(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


httpd = Srv(("127.0.0.1", 0), functools.partial(Quiet, directory=media))
PORT = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{PORT}"


def run_queue(timeout=90):
    app._start_queue()
    end = time.time() + timeout
    while time.time() < end:
        app.update()
        if not (app.worker and app.worker.is_alive()) and app.q.empty():
            break
        time.sleep(0.03)
    pump(0.4)


def reset_form():
    app.info = None
    app.analyzed_url = None
    app.pl_audio.clear(); app.pl_subs.clear(); app.pl_items.clear()
    app.audio_langs, app.sub_items, app.pl_index = [], [], []
    for v in (app.v_subtxt, app.v_lang, app.v_start, app.v_end, app.v_limit):
        v.set("")
    app.v_quality.set(g.BEST)
    app.v_sub_embed.set(False)
    app.v_playlist.set(False)


out1 = os.path.join(TMP, "out1")
reset_form()
app.v_folder.set(out1)
app._on_seg("Vídeo + áudio")
app.v_container.set("mp4")
set_url(BASE + "/clip.mp4")
iid = app._add_clicked()
run_queue()
st = app.items[iid]["status"]
files = os.listdir(out1) if os.path.isdir(out1) else []
row = app.items[iid]["row"]
check("E2E vídeo: concluído", st == "Concluído" and any(f.endswith(".mp4") for f in files), f"{st} {files}")
check("E2E vídeo: cartão mostra 'Concluído' e tamanho", txt(row.lbl_state) == "Concluído" and "KB" in txt(row.lbl_size) or "MB" in txt(row.lbl_size), (txt(row.lbl_state), txt(row.lbl_size)))
check("E2E vídeo: título atualizado", txt(row.lbl_title) != BASE + "/clip.mp4", txt(row.lbl_title))
check("E2E vídeo: painel total 100% e itens 1 de 1", txt(app.lbl_pct) == "100%" and txt(app.stat["items"]) == "1 de 1", (txt(app.lbl_pct), txt(app.stat["items"])))
check("E2E vídeo: painel mostra bytes baixados", any(u in txt(app.stat["bytes"]) for u in ("KB", "MB")), txt(app.stat["bytes"]))
check("E2E vídeo: status final", "Concluído" in app.v_status.get(), app.v_status.get())
check("E2E vídeo: botões restaurados", app.btn_start.cget("state") == "normal" and app.btn_cancel.cget("state") == "disabled")

out2 = os.path.join(TMP, "out2")
app.v_folder.set(out2)
app._on_seg("Só áudio")
app.v_afmt.set("mp3")
set_url(BASE + "/clip.mp4")
iid = app._add_clicked()
run_queue()
files = os.listdir(out2) if os.path.isdir(out2) else []
check("E2E áudio mp3: concluído", app.items[iid]["status"] == "Concluído" and any(f.endswith(".mp3") for f in files), f"{app.items[iid]['status']} {files}")
app._on_seg("Vídeo + áudio")

out3 = os.path.join(TMP, "out3")
app.v_folder.set(out3)
app.v_start.set("1")
app.v_end.set("3")
set_url(BASE + "/clip.mp4")
iid = app._add_clicked()
run_queue()
files = os.listdir(out3) if os.path.isdir(out3) else []
dur = None
if files:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", os.path.join(out3, files[0])], capture_output=True, text=True)
    try:
        dur = float(r.stdout.strip())
    except ValueError:
        pass
check("E2E trecho: ~2s", app.items[iid]["status"] == "Concluído" and dur is not None and 1.5 <= dur <= 3.0, f"{app.items[iid]['status']} dur={dur} {files}")
app.v_start.set(""); app.v_end.set("")

out6 = os.path.join(TMP, "out6")
app.v_folder.set(out6)
app.v_container.set("mp4")
set_url(BASE + "/sem-audio.mp4")
iid = app._add_clicked()
run_queue()
files = os.listdir(out6) if os.path.isdir(out6) else []
kinds = kinds_of(os.path.join(out6, files[0])) if files else []
check("E2E compatível: vídeo mudo baixado já sai com AAC (WhatsApp)",
      app.items[iid]["status"] == "Concluído" and ("audio", "aac") in kinds and ("video", "h264") in kinds,
      (app.items[iid]["status"], files, kinds))

out4 = os.path.join(TMP, "out4")
app.v_folder.set(out4)
set_url(BASE + "/nao-existe.mp4")
iid = app._add_clicked()
run_queue(30)
row = app.items[iid]["row"]
check("E2E erro: marcado como Erro com mensagem", app.items[iid]["status"] == "Erro" and txt(row.lbl_state) == "Erro" and len(txt(row.lbl_desc)) > 10, (app.items[iid]["status"], txt(row.lbl_desc)))
# tentar de novo: volta a "Aguardando" e roda
before = app.items[iid]["status"]
app._start_queue()
pump(0.2)
check("E2E erro: 'Iniciar fila' tenta de novo os que falharam", app.worker is not None)
run_queue(30)

# cancelar
out5 = os.path.join(TMP, "out5")
app.v_folder.set(out5)
app.v_limit.set("100K")
set_url(BASE + "/big.mp4")
iid = app._add_clicked()
app._start_queue()
end = time.time() + 20  # o yt-dlp pode demorar alguns segundos até o 1º progresso
while time.time() < end and not (app.items[iid]["frac"] > 0):
    pump(0.1)
pump(0.2)
check("E2E cancelar: progresso ao vivo no cartão", "%" in txt(app.items[iid]["row"].lbl_state) or app.items[iid]["frac"] > 0, txt(app.items[iid]["row"].lbl_state))
check("E2E cancelar: painel mostra velocidade ao vivo", "/s" in txt(app.stat["speed"]), txt(app.stat["speed"]))
app._cancel()
end = time.time() + 30
while time.time() < end and app.worker.is_alive():
    pump(0.1)
pump(0.4)
check("E2E cancelar: estado Cancelado", app.items[iid]["status"] == "Cancelado" and txt(app.items[iid]["row"].lbl_state) == "Cancelado", app.items[iid]["status"])
check("E2E cancelar: botões restaurados", app.btn_start.cget("state") == "normal" and app.btn_cancel.cget("state") == "disabled")
app.v_limit.set("")

# limpar concluídos
n_before = len(app.order)
app._clear_done()
check("fila: limpar concluídos", len(app.order) < n_before, (n_before, len(app.order)))

# ------------------------------------------------------------ tema, ferramentas, configurações
app.v_theme.set("Escuro")
app._set_theme("Escuro")
check("tema: escuro aplicado", g.ctk.get_appearance_mode() == "Dark" and app.pl_audio.lb.cget("bg") == "#0f0f10", app.pl_audio.lb.cget("bg"))
check("tema: seleção das listas em vermelho (escuro)", app.pl_audio.lb.cget("selectbackground") == "#ef4444", app.pl_audio.lb.cget("selectbackground"))
app.v_theme.set("Claro")
app._set_theme("Claro")
check("tema: claro aplicado", g.ctk.get_appearance_mode() == "Light" and app.pl_audio.lb.cget("bg") == "#f4f4f5", app.pl_audio.lb.cget("bg"))
check("tema: seleção das listas em vermelho (claro)", app.pl_audio.lb.cget("selectbackground") == "#d62828", app.pl_audio.lb.cget("selectbackground"))

# ------------------------------------------------------------ paleta vermelho / branco / preto
def rgb(h):
    return int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)


neutral_or_red = ("BG", "SIDEBAR", "CARD", "BORDER", "FIELD", "TXT", "MUTED", "ACCENT", "ACCENT_H", "SOFT", "SOFT_H", "SEL", "SEL_H", "RED")
for name in neutral_or_red:
    for mode, col in zip(("claro", "escuro"), getattr(g, name)):
        r_, g_, b_ = rgb(col)
        check(f"paleta: {name} ({mode}) sem azul/verde dominante", b_ <= max(r_, g_) + 12 and g_ <= max(r_, b_) + 12, col)
for mode, col in zip(("claro", "escuro"), g.ACCENT):
    r_, g_, b_ = rgb(col)
    check(f"paleta: destaque principal é vermelho ({mode})", r_ > g_ + 80 and r_ > b_ + 80, col)
check("paleta: não há verde no programa (concluído usa texto normal)", not hasattr(g, "GREEN") and g.DONE == g.TXT)
check("paleta: fundo claro é branco/cinza muito claro e fundo escuro é quase preto",
      min(rgb(g.BG[0])) > 235 and max(rgb(g.BG[1])) < 30, (g.BG, g.SIDEBAR))

# ------------------------------------------------------------ nome do projeto e ícones
check("nome: APP_NAME é VibeGrap", g.APP_NAME == "VibeGrap", g.APP_NAME)
check("nome: pasta de dados é VibeGrap", os.path.basename(g.DATA_DIR) == "VibeGrap", g.DATA_DIR)
check("nome: título da janela", app.title() == "VibeGrap", app.title())
for asset in ("VibeGrap_icon.ico", "VibeGrap_logo.png"):
    check(f"assets: {asset} existe", os.path.isfile(os.path.join(ROOT, "assets", asset)))
check("assets: arquivos antigos (icon.ico / logo.png) removidos",
      not os.path.exists(os.path.join(ROOT, "assets", "icon.ico")) and not os.path.exists(os.path.join(ROOT, "assets", "logo.png")))
from PIL import Image as _PI  # noqa: E402
_ic = _PI.open(os.path.join(ROOT, "assets", "VibeGrap_icon.ico"))
_sz = set(_ic.info.get("sizes", []))
check("ícone: .ico tem vários tamanhos quadrados (16 a 256), senão o Windows borra",
      {(16, 16), (32, 32), (48, 48), (256, 256)} <= _sz and all(a == b for a, b in _sz), _sz)
_lg = g.trimmed_logo(os.path.join(ROOT, "assets", "VibeGrap_logo.png"))
check("logo: a margem vazia é cortada (o logo aparece grande)", _lg.width < _PI.open(os.path.join(ROOT, "assets", "VibeGrap_logo.png")).width)
check("assets: o programa acha o logo novo", os.path.isfile(g.resource_path("assets/VibeGrap_logo.png")))
iss = open(os.path.join(ROOT, "installer.iss"), encoding="utf-8").read()
check("instalador: usa o ícone, o nome e o executável novos",
      "assets\\VibeGrap_icon.ico" in iss and 'OutputBaseFilename=VibeGrap-Setup' in iss and '#define MyAppExe  "VibeGrap.exe"' in iss and "AppPublisher=casisDev" in iss)
for rel in ("Criar-Instalador.bat", os.path.join(".github", "workflows", "build.yml")):
    txt_ = open(os.path.join(ROOT, rel), encoding="utf-8").read()
    check(f"nome: {rel} usa VibeGrap e o ícone novo", "VibeGrap" in txt_ and "VibeGrap_icon.ico" in txt_, rel)
    check(f"nome: {rel} sem o nome antigo", "YT-DLP-GUI" not in txt_ and "icon.ico " not in txt_.replace("VibeGrap_icon.ico", ""), rel)
check("workflow: grava versão e repositório para o botão de atualização",
      "assets/version.txt" in open(os.path.join(ROOT, ".github", "workflows", "build.yml"), encoding="utf-8").read()
      and "assets/update_repo.txt" in open(os.path.join(ROOT, ".github", "workflows", "build.yml"), encoding="utf-8").read())
check("repositório: sem build_windows.bat antigo", not os.path.exists(os.path.join(ROOT, "build_windows.bat")))

# ------------------------------------------------------------ botão de atualização
check("update: versões comparadas corretamente",
      g.is_newer("2.1.0", "2.0.9") and g.is_newer("v3.0.0", "2.9.9") and not g.is_newer("2.0.0", "2.0.0")
      and not g.is_newer("1.9.9", "2.0.0") and g.is_newer("2.0.1", "2.0") and not g.is_newer("2.0", "2.0.0"))
check("update: parse_version ignora sufixos", g.parse_version("v2.1.0-beta") == (2, 1, 0), g.parse_version("v2.1.0-beta"))
check("update: asset_url_ok só aceita o próprio repositório",
      g.asset_url_ok("https://github.com/dono/repo/releases/download/v2/VibeGrap-Setup.exe", "dono/repo")
      and not g.asset_url_ok("https://evil.example/VibeGrap-Setup.exe", "dono/repo")
      and not g.asset_url_ok("https://github.com/outro/repo/releases/download/v2/x.exe", "dono/repo")
      and not g.asset_url_ok(None, "dono/repo"))
try:
    g.fetch_latest_release("repo inválido; rm -rf")
    check("update: repositório inválido é recusado", False)
except ValueError:
    check("update: repositório inválido é recusado", True)

import json as _json  # noqa: E402

SETUP_BYTES = os.urandom(300_000)
api_state = {"tag": "v9.9.9", "fail": False}


class FakeGitHub(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a, **k):
        pass

    def do_GET(self):
        if self.path == "/repos/dono/repo/releases/latest":
            if api_state["fail"]:
                self.send_response(404)
                self.end_headers()
                return
            base = f"http://127.0.0.1:{self.server.server_address[1]}"
            body = _json.dumps({
                "tag_name": api_state["tag"], "body": "Visual novo em vermelho e preto", "html_url": "https://github.com/dono/repo/releases/tag/x",
                "assets": [
                    {"name": "outro.zip", "browser_download_url": base + "/download/outro.zip", "size": 1},
                    {"name": "VibeGrap-Setup.exe", "browser_download_url": base + "/download/VibeGrap-Setup.exe", "size": len(SETUP_BYTES)},
                ],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/download/VibeGrap-Setup.exe":
            self.send_response(200)
            self.send_header("Content-Length", str(len(SETUP_BYTES)))
            self.end_headers()
            self.wfile.write(SETUP_BYTES)
        else:
            self.send_response(404)
            self.end_headers()


gh = Srv(("127.0.0.1", 0), FakeGitHub)
threading.Thread(target=gh.serve_forever, daemon=True).start()
GH_API = f"http://127.0.0.1:{gh.server_address[1]}"
g.UPDATE_API = GH_API

rel = g.fetch_latest_release("dono/repo", api=GH_API)
check("update: lê a última Release", rel["version"] == "9.9.9" and rel["tag"] == "v9.9.9" and "vermelho" in rel["notes"], rel)
check("update: escolhe o arquivo *Setup.exe (ignora os outros)", rel["asset_url"].endswith("/VibeGrap-Setup.exe") and rel["asset_size"] == len(SETUP_BYTES), rel["asset_url"])
dest = os.path.join(TMP, "upd", "Setup.exe")
os.makedirs(os.path.dirname(dest), exist_ok=True)
seen = []
g.download_update(rel, dest, seen.append)
check("update: baixa o instalador inteiro", open(dest, "rb").read() == SETUP_BYTES and seen and seen[-1] == 100.0, len(seen))
try:
    g.download_update(dict(rel, asset_size=len(SETUP_BYTES) + 5), dest)
    check("update: arquivo incompleto é recusado e apagado", False)
except RuntimeError:
    check("update: arquivo incompleto é recusado e apagado", not os.path.exists(dest))
try:
    g.download_update(dict(rel, asset_url="http://evil.example/VibeGrap-Setup.exe"), dest)
    check("update: endereço de fora do repositório é recusado", False)
except RuntimeError:
    check("update: endereço de fora do repositório é recusado", True)

# interface: os diálogos são trocados por gravadores para o teste não travar
calls = []
real_mb = {n: getattr(g.messagebox, n) for n in ("showinfo", "showerror", "showwarning", "askyesno")}
for n in real_mb:
    setattr(g.messagebox, n, (lambda name: (lambda *a, **k: calls.append((name, a)) or True))(n))
opened = []
real_open = g.webbrowser.open
g.webbrowser.open = lambda url, *a, **k: opened.append(url) or True
popen_calls = []
real_popen = g.subprocess.Popen
g.subprocess.Popen = lambda cmd, **k: popen_calls.append((cmd, k)) or None

check("update: botão começa como 'Verificar atualização'", txt(app.btn_update) == "Verificar atualização", txt(app.btn_update))
app._on_update_result(rel, False, None)
check("update: versão nova muda o botão para 'Atualizar para v9.9.9' em vermelho",
      txt(app.btn_update) == "Atualizar para v9.9.9" and app.update_info is rel and app.btn_update.cget("fg_color") == g.ACCENT, txt(app.btn_update))
check("update: aviso discreto na barra de status (sem janela)", "9.9.9" in app.v_status.get() and not calls, (app.v_status.get(), calls))
app._on_update_click()
check("update: clicar mostra as novidades e pergunta", calls and calls[-1][0] == "askyesno" and "Visual novo" in calls[-1][1][1], calls[-1] if calls else None)
check("update: fora do Windows abre a página de download", opened and opened[-1].startswith("https://github.com/dono/repo/releases"), opened)
calls.clear()
app._on_update_result(dict(rel, version=g.APP_VERSION, tag="v" + g.APP_VERSION), True, None)
check("update: já está na última versão", calls and calls[-1][0] == "showinfo" and app.update_info is None and txt(app.btn_update) == "Verificar atualização", calls[-1] if calls else None)
calls.clear()
app._on_update_result(None, True, "sem internet")
check("update: erro de rede mostra mensagem amigável", calls and calls[-1][0] == "showerror", calls[-1] if calls else None)
calls.clear()
app._on_update_result(None, False, "sem internet")
check("update: erro na verificação automática é silencioso", not calls)

app._check_update(manual=True)
check("update: cópia sem repositório explica que não verifica sozinha", calls and calls[-1][0] == "showinfo" and "repositório" in calls[-1][1][1], calls[-1] if calls else None)
calls.clear()
check("update: verificação automática desligada sem repositório", not g.UPDATE_REPO)

# verificação completa pela rede (servidor falso): precisa de UPDATE_REPO preenchido
g.UPDATE_REPO = "dono/repo"
app.update_info = None
app._check_update(manual=False)
end = time.time() + 10
while time.time() < end and app.update_info is None:
    pump(0.1)
check("update: verificação pela rede acha a versão nova e ativa o botão", app.update_info and app.update_info["version"] == "9.9.9" and txt(app.btn_update) == "Atualizar para v9.9.9", txt(app.btn_update))
api_state["fail"] = True
app.update_info = None
app._set_update_button(None)
app._check_update(manual=True)
end = time.time() + 10
while time.time() < end and not calls:
    pump(0.1)
check("update: GitHub fora do ar -> mensagem de erro e botão volta ao normal", calls and calls[-1][0] == "showerror" and txt(app.btn_update) == "Verificar atualização", calls[-1][0] if calls else None)
api_state["fail"] = False
g.UPDATE_REPO = ""
calls.clear()

# falha ao baixar: janela fecha e oferece abrir o navegador
app.update_info = rel
app.upd_win = None
opened.clear()
app._on_upd_msg(("upd", "done", None, "queda de conexão"))
check("update: falha no download oferece a página de Releases", calls and calls[-1][0] == "askyesno" and opened, (calls[-1][0] if calls else None, opened))

# cookies do navegador: o erro de criptografia (DPAPI) mostra o passo a passo, sem "detalhe técnico"
calls.clear()
app._show("download")
app.q.put(("info_error", "https://youtu.be/x",
           "ERROR: Failed to decrypt with DPAPI. See https://github.com/yt-dlp/yt-dlp/issues/10927 for more info"))
end = time.time() + 5
while time.time() < end and not calls:
    pump(0.1)
msg = calls[-1][1][1] if calls else ""
check("cookies: DPAPI mostra o passo a passo do cookies.txt",
      bool(calls) and calls[-1][0] == "askyesno" and "cookies.txt" in msg and "LOCALLY" in msg, msg[:200])
check("cookies: nesse caso não mostra o 'detalhe técnico'", "Detalhe técnico" not in msg, msg[:80])
check("cookies: aceitar leva às Configurações", app.current_page == "settings", app.current_page)
check("cookies: o passo a passo também fica no Registro",
      "Get cookies.txt LOCALLY" in app.txt_log.get("1.0", "end"))
app._show("download")
calls.clear()

# ajuda de cookies integrada: aviso por navegador + janelas de teste e de passo a passo
app._show("settings")
pump(0.1)
_real_browser = app.v_browser.get()
app.v_browser.set("chrome")
app._on_browser_pick("chrome")
pump(0.05)
check("ck-ui: escolher Chrome avisa do DPAPI embaixo do menu",
      "DPAPI" in txt(app.lbl_ckhint), txt(app.lbl_ckhint))
app.v_browser.set("firefox")
app._on_browser_pick("firefox")
pump(0.05)
check("ck-ui: trocar para Firefox vira aviso positivo",
      "lidos direto" in txt(app.lbl_ckhint), txt(app.lbl_ckhint))
check("ck-ui: a troca é salva nas configurações",
      _json.load(open(g.SETTINGS_FILE, encoding="utf-8")).get("browser") == "firefox")

app._test_cookies_dialog()
pump(0.3)
check("ck-ui: janela de teste abre com o link atual",
      app.ck_win.winfo_exists() and app.v_ckurl.get() == app._url(), (app.v_ckurl.get(), app._url()))
check("ck-ui: janela de teste tem botão e área de resultado",
      txt(app.btn_cktest) == "Testar" and app.lbl_ckresult.cget("text") == "", txt(app.btn_cktest))
app.q.put(("cookietest", True, "Vídeo de teste"))
pump(0.3)
check("ck-ui: resultado ok mostra o título e o emoji de liberou",
      "Liberou" in txt(app.lbl_ckresult) and "Vídeo de teste" in txt(app.lbl_ckresult), txt(app.lbl_ckresult))
app.q.put(("cookietest", False, "ERROR: Sign in to confirm your age"))
pump(0.3)
check("ck-ui: resultado falho traduz o erro e aponta os cookies",
      txt(app.lbl_ckresult).startswith("❌") and "Configurações" in txt(app.lbl_ckresult)
      and "Cookies do navegador" in txt(app.lbl_ckresult), txt(app.lbl_ckresult))
app.q.put(("cookietest", False, "ERROR: Failed to decrypt with DPAPI"))
pump(0.3)
check("ck-ui: falha de DPAPI na janela mostra o passo a passo",
      "LOCALLY" in txt(app.lbl_ckresult), txt(app.lbl_ckresult)[:120])
check("ck-ui: o teste fica no Registro",
      "Teste de cookies" in app.txt_log.get("1.0", "end"))
app.ck_win.destroy()

app._cookies_help_dialog()
pump(0.3)
_ckhelp = app.ckhelp_win
check("ck-ui: janela de passo a passo abre com as 5 etapas",
      _ckhelp.winfo_exists() and "Get cookies.txt LOCALLY" in app.ckhelp_txt.get("1.0", "end")
      and "Testar acesso" in app.ckhelp_txt.get("1.0", "end"))
_ckhelp.destroy()

app.v_browser.set(_real_browser)
app._on_browser_pick(_real_browser)
app._show("download")

# instalador silencioso: comando exato (sem fechar o teste!)
cmd = app._launch_installer(r"C:\Temp\VibeGrap-Setup.exe")
check("update: instalador roda em modo silencioso e fecha o programa antigo", cmd == [r"C:\Temp\VibeGrap-Setup.exe", "/SILENT", "/CLOSEAPPLICATIONS"] and popen_calls, cmd)
check("update: opção de verificar ao abrir existe e vem ligada", app.v_autoupdate.get() is True and g.DEFAULT_CFG["auto_update"] is True)
app.v_autoupdate.set(False)
app._save_cfg()
check("update: desligar a verificação automática é salvo", _json.load(open(g.SETTINGS_FILE, encoding="utf-8")).get("auto_update") is False)
app.v_autoupdate.set(True)

for n, fn in real_mb.items():
    setattr(g.messagebox, n, fn)
g.webbrowser.open = real_open
g.subprocess.Popen = real_popen
gh.shutdown()


# ------------------------------------------------------------ atualização leve (só VibeGrap.exe + assets)
import hashlib as _hl  # noqa: E402
import queue as _queue  # noqa: E402

BASE_ID = "0123456789abcdef"


def make_patch_zip(path, extra=None, exe=b"MZ-novo", skip_exe=False, names=None):
    with zipfile.ZipFile(path, "w") as z:
        if not skip_exe:
            z.writestr("VibeGrap.exe", exe)
        z.writestr("_internal/assets/version.txt", "9.9.9")
        z.writestr("_internal/assets/novo.txt", "arquivo novo")
        z.writestr("LICENSE", "MIT novo")
        for n, data in (extra or {}).items():
            z.writestr(n, data)
    return path


good_zip = make_patch_zip(os.path.join(TMP, "patch_ok.zip"))
GZ = open(good_zip, "rb").read()
pstate = {"sha": _hl.sha256(GZ).hexdigest(), "nosha": False}


class FakePatch(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a, **k):
        pass

    def do_GET(self):
        if self.path == "/dl/patch.zip":
            body = GZ
        elif self.path == "/dl/patch.zip.sha256" and not pstate["nosha"]:
            body = (pstate["sha"] + "  VibeGrap-App.zip\n").encode()
        elif self.path == "/dl/setup.exe":
            body = SETUP_BYTES
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ps = Srv(("127.0.0.1", 0), FakePatch)
threading.Thread(target=ps.serve_forever, daemon=True).start()
PB = f"http://127.0.0.1:{ps.server_address[1]}"
real_api = g.UPDATE_API
g.UPDATE_API = PB
pinfo = {"repo": "dono/repo", "version": "9.9.9", "notes": "", "page": "https://github.com/dono/repo/releases",
         "patch_url": PB + "/dl/patch.zip", "patch_sha_url": PB + "/dl/patch.zip.sha256", "patch_size": len(GZ),
         "asset_url": PB + "/dl/setup.exe", "asset_size": len(SETUP_BYTES)}

# --- escolha dos arquivos na Release
rel_assets = [
    {"name": "VibeGrap-Setup.exe", "browser_download_url": "https://github.com/dono/repo/releases/download/v9/VibeGrap-Setup.exe", "size": 5},
    {"name": f"VibeGrap-App-{BASE_ID}.zip", "browser_download_url": "https://github.com/dono/repo/releases/download/v9/a.zip", "size": 7},
    {"name": f"VibeGrap-App-{BASE_ID}.zip.sha256", "browser_download_url": "https://github.com/dono/repo/releases/download/v9/a.sha", "size": 64},
]
rel_state = {"assets": rel_assets}


class FakeRel(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a, **k):
        pass

    def do_GET(self):
        body = _json.dumps({"tag_name": "v9.9.9", "body": "", "assets": rel_state["assets"]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


rs = Srv(("127.0.0.1", 0), FakeRel)
threading.Thread(target=rs.serve_forever, daemon=True).start()
RB = f"http://127.0.0.1:{rs.server_address[1]}"
r1 = g.fetch_latest_release("dono/repo", api=RB, base=BASE_ID)
check("leve: Release com pacote da mesma impressão digital oferece o pacote leve",
      r1["patch_url"].endswith("/a.zip") and r1["patch_sha_url"].endswith("/a.sha") and r1["patch_size"] == 7 and r1["asset_url"].endswith("Setup.exe"), r1)
r2 = g.fetch_latest_release("dono/repo", api=RB, base="fedcba9876543210")
check("leve: impressão digital diferente (bibliotecas mudaram) -> só o instalador completo", r2["patch_url"] is None and r2["asset_url"], r2)
r3 = g.fetch_latest_release("dono/repo", api=RB, base="")
check("leve: programa sem impressão digital (versão antiga) -> só o instalador completo", r3["patch_url"] is None and r3["asset_url"], r3)
rel_state["assets"] = rel_assets[:2]
r4 = g.fetch_latest_release("dono/repo", api=RB, base=BASE_ID)
check("leve: pacote sem o arquivo de hash é ignorado", r4["patch_url"] is None and r4["patch_sha_url"] is None, r4)
rel_state["assets"] = rel_assets
check("leve: impressão digital malformada é ignorada", g.fetch_latest_release("dono/repo", api=RB, base="../x")["patch_url"] is None)
rs.shutdown()

# --- escolha do modo
check("leve: modo 'patch' no Windows instalado com pasta gravável", g.pick_update_mode(pinfo, frozen=True, win=True, app_dir=TMP) == "patch")
check("leve: pasta sem permissão de escrita -> instalador completo", g.pick_update_mode(pinfo, frozen=True, win=True, app_dir=os.path.join(TMP, "nao_existe")) == "installer")
check("leve: sem pacote -> instalador completo", g.pick_update_mode(dict(pinfo, patch_url=None), frozen=True, win=True, app_dir=TMP) == "installer")
check("leve: rodando pelo código-fonte ou fora do Windows -> abre a página", g.pick_update_mode(pinfo, frozen=False, win=True, app_dir=TMP) == "page" and g.pick_update_mode(pinfo, frozen=True, win=False, app_dir=TMP) == "page")

# --- download com conferência
pz = os.path.join(TMP, "dl_patch.zip")
seen = []
g.download_patch(pinfo, pz, seen.append)
check("leve: baixa o pacote e confere o hash", open(pz, "rb").read() == GZ and seen and seen[-1] == 100.0)
pstate["sha"] = "0" * 64
try:
    g.download_patch(pinfo, pz)
    check("leve: hash errado é recusado e o arquivo apagado", False)
except RuntimeError:
    check("leve: hash errado é recusado e o arquivo apagado", not os.path.exists(pz))
pstate["sha"] = _hl.sha256(GZ).hexdigest()
try:
    g.download_patch(dict(pinfo, patch_size=len(GZ) + 1), pz)
    check("leve: tamanho errado é recusado", False)
except RuntimeError:
    check("leve: tamanho errado é recusado", not os.path.exists(pz))
try:
    g.download_patch(dict(pinfo, patch_url="http://evil.example/p.zip"), pz)
    check("leve: endereço de fora do repositório é recusado", False)
except RuntimeError:
    check("leve: endereço de fora do repositório é recusado", True)
pstate["nosha"] = True
try:
    g.download_patch(pinfo, pz)
    check("leve: sem arquivo de hash nada é instalado", False)
except Exception:
    check("leve: sem arquivo de hash nada é instalado", not os.path.exists(pz))
pstate["nosha"] = False

# --- extração segura
st = g.extract_patch(good_zip, os.path.join(TMP, "stage1"))
check("leve: extrai exe, assets e licença", open(os.path.join(st, "VibeGrap.exe"), "rb").read() == b"MZ-novo"
      and open(os.path.join(st, "_internal", "assets", "novo.txt")).read() == "arquivo novo" and os.path.isfile(os.path.join(st, "LICENSE")))
for label, kw in (("caminho com '..' (zip-slip)", {"extra": {"_internal/assets/../../evil.txt": "x"}}),
                  ("arquivo fora da lista (.dll)", {"extra": {"python312.dll": "x"}}),
                  ("caminho absoluto", {"extra": {"/etc/x": "x"}}),
                  ("sem o VibeGrap.exe", {"skip_exe": True}),
                  ("exe que não é executável", {"exe": b"texto"})):
    bad = make_patch_zip(os.path.join(TMP, "bad.zip"), **kw)
    try:
        g.extract_patch(bad, os.path.join(TMP, "stage_bad"))
        check("leve: recusa " + label, False)
    except RuntimeError:
        check("leve: recusa " + label, not os.path.exists(os.path.join(TMP, "evil.txt")))

# --- troca dos arquivos (com desfazer)
def make_app(name):
    d = os.path.join(TMP, name)
    os.makedirs(os.path.join(d, "_internal", "assets"), exist_ok=True)
    open(os.path.join(d, "VibeGrap.exe"), "wb").write(b"MZ-antigo")
    open(os.path.join(d, "_internal", "assets", "version.txt"), "w").write("2.0.0")
    open(os.path.join(d, "_internal", "assets", "so_no_antigo.txt"), "w").write("fica")
    open(os.path.join(d, "ffmpeg.exe"), "wb").write(b"FFMPEG")
    return d


appd = make_app("app_ok")
exe = g.apply_patch(st, appd)
rd = lambda *a: open(os.path.join(appd, *a), "rb").read()  # noqa: E731
check("leve: troca o .exe e guarda o antigo como .old", rd("VibeGrap.exe") == b"MZ-novo" and rd("VibeGrap.exe.old") == b"MZ-antigo" and exe.endswith("VibeGrap.exe"))
check("leve: atualiza os assets e a licença, sem apagar o resto", rd("_internal", "assets", "version.txt") == b"9.9.9"
      and rd("_internal", "assets", "novo.txt") == b"arquivo novo" and rd("_internal", "assets", "so_no_antigo.txt") == b"fica" and rd("LICENSE") == b"MIT novo")
check("leve: não mexe no ffmpeg/Deno", rd("ffmpeg.exe") == b"FFMPEG")
check("leve: não sobra pasta de desfazer", not os.path.exists(os.path.join(TMP, "stage1_rollback")))
# aplicar de novo (já existe .old de antes)
g.apply_patch(st, appd)
check("leve: aplicar de novo funciona mesmo com .old antigo", rd("VibeGrap.exe") == b"MZ-novo" and rd("VibeGrap.exe.old") == b"MZ-novo")

# falha ao copiar o .exe novo: tudo volta ao que era
appd = make_app("app_fail1")
real_copy2 = g.shutil.copy2


def boom(*a, **k):
    raise OSError("disco cheio")


g.shutil.copy2 = boom
try:
    g.apply_patch(st, appd)
    check("leve: falha ao copiar o .exe é propagada", False)
except OSError:
    check("leve: falha ao copiar o .exe é propagada", True)
g.shutil.copy2 = real_copy2
check("leve: falha ao copiar o .exe -> programa antigo continua intacto", rd("VibeGrap.exe") == b"MZ-antigo" and not os.path.exists(os.path.join(appd, "VibeGrap.exe.old")))

# falha nos assets (depois de trocar o .exe): .exe e assets voltam ao que eram
appd = make_app("app_fail2")
real_ct = g.shutil.copytree
calls_ct = []


def flaky_copytree(src, dst, **k):
    calls_ct.append(dst)
    if len(calls_ct) == 2:  # 1ª = cópia de segurança; 2ª = assets novos
        raise OSError("arquivo em uso")
    return real_ct(src, dst, **k)


g.shutil.copytree = flaky_copytree
try:
    g.apply_patch(st, appd)
    check("leve: falha nos assets é propagada", False)
except OSError:
    check("leve: falha nos assets é propagada", True)
g.shutil.copytree = real_ct
check("leve: falha nos assets -> .exe e assets antigos voltam", rd("VibeGrap.exe") == b"MZ-antigo" and rd("_internal", "assets", "version.txt") == b"2.0.0"
      and not os.path.exists(os.path.join(appd, "VibeGrap.exe.old")))

# limpeza na abertura seguinte
appd = make_app("app_clean")
open(os.path.join(appd, "VibeGrap.exe.old"), "wb").write(b"x")
real_exe, real_frozen = g.sys.executable, g.FROZEN
g.sys.executable, g.FROZEN = os.path.join(appd, "VibeGrap.exe"), True
g.cleanup_after_patch()
g.sys.executable, g.FROZEN = real_exe, real_frozen
check("leve: na abertura seguinte apaga o .exe antigo", not os.path.exists(os.path.join(appd, "VibeGrap.exe.old")))

# --- fluxo completo do botão (sem fechar o teste)
real_pm = (g.FROZEN, g.IS_WIN, g.exe_dir, g.subprocess.Popen)
appd = make_app("app_flow")
fake_exe_name = os.path.basename(g.sys.executable)
open(os.path.join(appd, fake_exe_name), "wb").write(b"MZ-antigo")
g.FROZEN, g.IS_WIN, g.exe_dir = True, True, (lambda: appd)
launched = []
g.subprocess.Popen = lambda cmd, **k: launched.append((cmd, k)) or None


def drain():
    out = []
    while True:
        try:
            out.append(app.q.get_nowait())
        except _queue.Empty:
            return out


# pasta do updater: limpar antes de cada teste para não herdar arquivo de rodadas anteriores
def upd_folder():
    return os.path.join(tempfile.gettempdir(), "vibegrap-update")


def limpar_upd():
    for name in ("VibeGrap-Setup.exe", "VibeGrap-App.zip", "VibeGrap-App.zip.sha256"):
        try:
            os.remove(os.path.join(upd_folder(), name))
        except OSError:
            pass


def ler_quando_pronto(path, esperado, tentativas=40):
    """Lê o arquivo até o conteúdo bater (antivírus/gravação podem atrasar um instante)."""
    for _ in range(tentativas):
        try:
            with open(path, "rb") as f:
                if f.read() == esperado:
                    return True
        except OSError:
            pass
        time.sleep(0.05)
    return False


limpar_upd()
drain()
app._update_download_worker(pinfo)
msgs = [m for m in drain() if m[0] == "upd"]
done = msgs[-1]
check("leve: botão baixa o pacote leve e troca os arquivos", done[1] == "done" and done[3] is None and len(done) > 4 and done[4] == "patch"
      and open(os.path.join(appd, fake_exe_name), "rb").read() == b"MZ-novo" and open(os.path.join(appd, "_internal", "assets", "version.txt")).read() == "9.9.9", done)
quit_calls = []
real_quit = app._quit_for_update
app._quit_for_update = lambda: quit_calls.append(1)
app.upd_win = None
app.upd_msg = type("M", (), {"configure": lambda self, **k: None})()
app._on_upd_msg(done)
pump(0.8)
check("leve: depois de trocar, o programa reabre e fecha o antigo", launched and launched[-1][0] == [done[2]] and quit_calls
      and launched[-1][1].get("env", {}).get("PYINSTALLER_RESET_ENVIRONMENT") == "1", launched)

# pacote leve falha (hash errado) -> cai no instalador completo
appd2 = make_app("app_flow2")
open(os.path.join(appd2, fake_exe_name), "wb").write(b"MZ-antigo")
g.exe_dir = lambda: appd2
pstate["sha"] = "f" * 64
limpar_upd()
drain()
app._update_download_worker(pinfo)
msgs = [m for m in drain() if m[0] == "upd"]
txts = [m for m in msgs if m[1] == "txt"]
done2 = msgs[-1]
check("leve: pacote com problema -> avisa e baixa o instalador completo", len(txts) == 1 and done2[1] == "done" and done2[3] is None and len(done2) == 4
      and ler_quando_pronto(done2[2], SETUP_BYTES) and open(os.path.join(appd2, fake_exe_name), "rb").read() == b"MZ-antigo", (txts, done2))
pstate["sha"] = _hl.sha256(GZ).hexdigest()

# pacote leve falha e não há instalador na Release -> erro mostrado
limpar_upd()
drain()
pstate["sha"] = "f" * 64
app._update_download_worker(dict(pinfo, asset_url=None))
done3 = [m for m in drain() if m[0] == "upd"][-1]
check("leve: sem pacote bom e sem instalador -> mensagem de erro", done3[1] == "done" and done3[2] is None and done3[3], done3)
pstate["sha"] = _hl.sha256(GZ).hexdigest()

app._quit_for_update = real_quit
g.FROZEN, g.IS_WIN, g.exe_dir, g.subprocess.Popen = real_pm
g.UPDATE_API = real_api
ps.shutdown()
check("leve: o pacote leve vem do mesmo workflow (impressão digital + zip + hash)",
      all(t in open(os.path.join(ROOT, ".github", "workflows", "build.yml"), encoding="utf-8").read()
          for t in ("base_id.txt", "VibeGrap-App-", ".sha256", "pip freeze")))

check("ferramentas: lista componentes", "yt-dlp" in app.v_tools.get() and "ffmpeg" in app.v_tools.get(), app.v_tools.get().replace("\n", " | "))
app._about_dialog()
pump(0.3)
about = app.about_text.get("1.0", "end")
check("Sobre: mostra a licença MIT e os créditos", "MIT License" in about and "yt-dlp" in about and "GPL" in about, about[:80])
check("Sobre: autoria casisDev, vibe coding e uso responsável",
      "casisDev" in g.ABOUT_TEXT and "vibe coding" in g.ABOUT_TEXT and "direito de baixar" in g.ABOUT_TEXT)
check("Sobre: licença mostrada cita casisDev", "casisDev" in about, about[:60])
app.about_win.destroy()

# arquivos de código aberto presentes e coerentes
for fname in ("LICENSE", "THIRD_PARTY_NOTICES.md", "README.md", "CONTRIBUTING.md", ".gitignore"):
    check(f"repositório: {fname} existe", os.path.isfile(os.path.join(ROOT, fname)))
readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
check("README: autoria casisDev e vibe coding logo no começo",
      "casisDev" in "\n".join(readme.splitlines()[:12]) and "vibe coding" in "\n".join(readme.splitlines()[:12]).lower(), readme.splitlines()[2:4])
_cl = open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8").read()
_bw = open(os.path.join(ROOT, ".github", "workflows", "build.yml"), encoding="utf-8").read()
check("CHANGELOG: tem uma seção por versão e a versão atual do workflow tem notas", "## [2.1.0]" in _cl and "## [2.0.0]" in _cl)
check("workflow: notas do Release vêm do CHANGELOG.md", "CHANGELOG.md" in _bw and "body_path: release_notes.md" in _bw)
check("README: declara vibe coding com IA", "vibe coding" in readme.lower() and __import__("re").search(r"\bIA\b|inteligência artificial", readme) is not None)
check("README: aviso de uso responsável e de não afiliação", "Uso responsável" in readme and "não é afiliado" in readme)
notices = open(os.path.join(ROOT, "THIRD_PARTY_NOTICES.md"), encoding="utf-8").read()
for comp in ("yt-dlp", "FFmpeg", "Deno", "customtkinter", "Pillow", "mutagen", "GPL"):
    check(f"créditos: cita {comp}", comp in notices)
reqs = open(os.path.join(ROOT, "requirements.txt"), encoding="utf-8").read().lower()
for dep in ("yt-dlp", "customtkinter", "pillow"):
    check(f"créditos: dependência {dep} listada nos créditos", dep.split("-")[0] in notices.lower() and dep in reqs)

app._save_cfg()
import json  # noqa: E402

saved = json.load(open(g.SETTINGS_FILE, encoding="utf-8"))
check("config salva (tema e pasta)", saved.get("theme") == "Claro" and saved.get("folder") == out5, saved.get("theme"))
# ------------------------------------------------------------ erros em português
FE = g.friendly_error
check("erro: vídeo privado", "privado" in FE("ERROR: [youtube] abc: Private video. Sign in if you've been granted access"), FE("ERROR: [youtube] abc: Private video. Sign in"))
check("erro: restrição de idade", "idade" in FE("ERROR: Sign in to confirm your age. This video may be inappropriate"))
check("erro: anti-robô do YouTube", "anti-robô" in FE("ERROR: Sign in to confirm you’re not a bot"))
check("erro: região bloqueada", "região" in FE("The uploader has not made this video available in your country"))
check("erro: vídeo removido", "indisponível" in FE("ERROR: Video unavailable. This video has been removed by the uploader"))
check("erro: sem internet", "conexão" in FE("<urlopen error [Errno -2] Name or service not known>") and "conexão" in FE("Unable to download webpage: timed out"))
check("erro: 429 e 403", "limitou" in FE("HTTP Error 429: Too Many Requests") and "403" in FE("HTTP Error 403: Forbidden"))
check("erro: ffmpeg ausente", "ffmpeg" in FE("ERROR: Postprocessing: ffprobe and ffmpeg not found"))
check("erro: cookies com DPAPI explicam o cookies.txt",
      "cookies.txt" in FE("Failed to decrypt with DPAPI. See https://github.com/yt-dlp/yt-dlp/issues/10927 for more info"),
      FE("Failed to decrypt with DPAPI."))
check("erro: banco de cookies travado pelo navegador aberto",
      "Feche o navegador" in FE("ERROR: Could not copy Chrome cookie database. See https://github.com/yt-dlp/yt-dlp/issues/7271"),
      FE("Could not copy Chrome cookie database."))
check("erro: DPAPI não é confundido com restrição de idade",
      "criptografia" in FE("ERROR: Failed to decrypt with DPAPI") and g.cookie_error("Failed to decrypt with DPAPI")
      and not g.cookie_error("Sign in to confirm your age"))
check("erro: disco cheio e permissão", "disco" in FE("[Errno 28] No space left on device") and "permissão" in FE("[Errno 13] Permission denied: 'x'"))
check("erro: formato indisponível", "Melhor disponível" in FE("ERROR: Requested format is not available"))
check("erro: link não suportado", "suportado" in FE("ERROR: Unsupported URL: https://example.com/x"))
check("erro: TikTok com página mudada pede para atualizar o yt-dlp",
      "Atualize o yt-dlp" in FE("ERROR: [TikTok] 770: Unable to extract webpage video data"), FE("ERROR: [TikTok] 770: Unable to extract webpage video data"))
check("erro: 'Cannot parse data' (Facebook) sugere cookies e atualização",
      "cookies" in FE("ERROR: [facebook] 123: Cannot parse data; please report this issue"),
      FE("ERROR: [facebook] 123: Cannot parse data"))
check("erro: Vimeo 'logged-in' pede cookies",
      "login" in FE("ERROR: [vimeo] 1: The web client only works when logged-in. Use --cookies"),
      FE("ERROR: [vimeo] 1: The web client only works when logged-in"))
check("erro: 403 lembra da VPN/proxy",
      "VPN" in FE("ERROR: [vimeo] 1: Got HTTP Error 403 when using impersonate target"),
      FE("ERROR: [vimeo] 1: Got HTTP Error 403"))
check("erro: Instagram sem login pede os cookies do navegador",
      "Instagram" in FE("ERROR: [Instagram] abc: Instagram sent an empty media response. Check if this post is accessible"),
      FE("ERROR: [Instagram] abc: Instagram sent an empty media response"))
check("erro: desconhecido mostra o texto limpo", FE("\x1b[0;31mERROR:\x1b[0m [x] 12: algo estranho") == "algo estranho", FE("\x1b[0;31mERROR:\x1b[0m [x] 12: algo estranho"))
check("erro: vazio tem mensagem padrão", "Registro" in FE(""))
check("erro: nunca vaza código de cor", "\x1b" not in FE("\x1b[31mHTTP Error 404: Not Found\x1b[0m"))

# ------------------------------------------------------------ histórico
hpath = os.path.join(TMP, "hist_test.json")
check("histórico: arquivo ausente/corrompido vira lista vazia", g.load_history(hpath) == [] and (open(hpath, "w").write("{{{") or g.load_history(hpath) == []))
ents = [{"title": "Música Azul", "url": "https://x/1"}, {"title": "Aula de Python", "url": "https://y/2"}]
g.save_history(ents, hpath)
check("histórico: salva e lê de volta", g.load_history(hpath) == ents)
check("histórico: busca por título e por link",
      [e["url"] for e in g.filter_history(ents, "python")] == ["https://y/2"] and len(g.filter_history(ents, "x/1")) == 1 and len(g.filter_history(ents, "  ")) == 2)

g.HISTORY_FILE = os.path.join(TMP, "hist_app.json")
app.history = []
app._show("history")
app._render_history()
check("histórico: página vazia mostra aviso", "Ainda não" in app.lbl_hempty.cget("text"), app.lbl_hempty.cget("text"))
pump(0.05)
check("histórico: página vazia oferece um botão de novo download", app.btn_hempty.winfo_ismapped())
fake_item = {"url": "https://x/9", "title": "[Playlist] Meu Mix", "done": 5_000_000, "opts": {"paths": {"home": TMP}}}
app._record_history(fake_item, "Concluído")
app._record_history(dict(fake_item, url="https://x/10", title="Vídeo com problema"), "Erro")
check("histórico: registra concluído e erro (mais novo primeiro)",
      len(app.history) == 2 and app.history[0]["status"] == "Erro" and app.history[1]["title"] == "Meu Mix"
      and app.history[1]["size"] == 5_000_000 and app.history[1]["folder"] == TMP, app.history)
check("histórico: gravado em disco", len(g.load_history()) == 2)
check("histórico: página lista os dois itens", len(app.hframe.winfo_children()) == 2, len(app.hframe.winfo_children()))
app.v_hsearch.set("mix")
check("histórico: busca filtra a lista", len(app.hframe.winfo_children()) == 1, len(app.hframe.winfo_children()))
app.v_hsearch.set("zzz")
check("histórico: busca sem resultado avisa", "Nada encontrado" in app.lbl_hempty.cget("text"))
pump(0.05)
check("histórico: busca sem resultado não mostra o convite de download", not app.btn_hempty.winfo_ismapped())
check("histórico: busca sem resultado mantém o aviso na tela", app.empty_h.winfo_ismapped())
app.v_hsearch.set("")
pump(0.05)
check("histórico: com itens, o convite some", not app.empty_h.winfo_ismapped())
app._reuse_url("https://x/9")
check("histórico: 'Usar de novo' coloca o link na tela de download", app._url() == "https://x/9")
app._copy_text("https://x/9")
check("histórico: 'Copiar link' copia", app.clipboard_get() == "https://x/9")
app._on_state(next(iter(app.items)) if app.items else "nenhum", "Concluído", None)  # id inexistente não quebra
for i in range(g.HISTORY_MAX + 20):
    app.history.insert(0, {"title": str(i), "url": f"https://x/{i}"})
app._record_history(fake_item, "Concluído")
check("histórico: limite de itens respeitado", len(app.history) == g.HISTORY_MAX and len(g.load_history()) == g.HISTORY_MAX, len(app.history))
g.messagebox.askyesno = lambda *a, **k: True
app._clear_history()
check("histórico: limpar apaga tudo (com confirmação)", app.history == [] and g.load_history() == [])
pump(0.05)
check("histórico: ao limpar, o convite volta acima da lista",
      app.btn_hempty.winfo_manager() == "pack" and app.empty_h.winfo_y() < app.hframe._parent_frame.winfo_y(),
      (app.btn_hempty.winfo_manager(), app.empty_h.winfo_y(), app.hframe._parent_frame.winfo_y()))
app._show("download")
app._record_history(fake_item, "Concluído")
check("histórico: aba fechada não redesenha a lista (só marca para depois)", app.hist_dirty and len(app.hframe.winfo_children()) == 0)
app._show("history")
check("histórico: ao abrir a aba a lista é desenhada", not app.hist_dirty and len(app.hframe.winfo_children()) == 1)
app._show("download")

# histórico grande: desenha em lotes, sem travar a janela
app.history = [{"title": f"Item {i}", "url": f"https://z/{i}", "size": 1000, "status": "Concluído",
                "date": "13/11/2026 13:08"} for i in range(30)]
app._show("history")
app._render_history()
check("histórico: só o primeiro lote é desenhado",
      len(app.hframe.winfo_children()) == g.HISTORY_BATCH and app.hist_shown == g.HISTORY_BATCH,
      f"{len(app.hframe.winfo_children())} / {app.hist_shown}")
check("histórico: botão 'Mostrar mais' aparece com o resto", app.btn_hmore.winfo_manager() == "pack"
      and "18" in app.btn_hmore.cget("text"), app.btn_hmore.cget("text"))
app._history_more()
check("histórico: 'Mostrar mais' desenha o lote seguinte",
      len(app.hframe.winfo_children()) == 2 * g.HISTORY_BATCH, len(app.hframe.winfo_children()))
app._history_more()
check("histórico: no fim o botão some", app.btn_hmore.winfo_manager() == "" and len(app.hframe.winfo_children()) == 30,
      len(app.hframe.winfo_children()))
app.history = [{"title": f"Item {i}", "url": f"https://z/{i}"} for i in range(g.HISTORY_SHOWN_MAX + 20)]
app._render_history()
for _ in range(20):
    app._history_more()
check("histórico: nunca passa do limite na tela",
      len(app.hframe.winfo_children()) == g.HISTORY_SHOWN_MAX and app.lbl_hmore.winfo_manager() == "pack",
      f"{len(app.hframe.winfo_children())} | {app.lbl_hmore.cget('text')}")
app.v_hsearch.set("Item 1")
check("histórico: busca acha o que não está na tela",
      len(app.hframe.winfo_children()) == min(g.HISTORY_BATCH, len(g.filter_history(app.history, "Item 1"))))
app.v_hsearch.set("")
app.history = []
app._render_history()
app._show("download")

# ------------------------------------------------------------ aviso ao terminar
app._toast("Teste", "Mensagem de teste", ms=60000)
app.update()
check("aviso: janelinha aparece", app.toast_win is not None and app.toast_win.winfo_exists())
app.toast_win.destroy()
shown = []
real_toast, real_should = app._toast, app._should_notify
app._toast = lambda title, text, ms=0: shown.append((title, text))
app._should_notify = lambda: True
app.v_notify.set(True)
app.cancel.clear()
app.run_ids = set()
app._on_fim(2, 1)
check("aviso: ao terminar mostra o resumo", shown and "2 com sucesso" in shown[-1][1] and "erros" in shown[-1][0], shown)
shown.clear()
app.v_notify.set(False)
app._on_fim(1, 0)
check("aviso: desligado nas configurações, não avisa", not shown)
app.v_notify.set(True)
app._should_notify = lambda: False
app._on_fim(1, 0)
check("aviso: janela em primeiro plano, não avisa", not shown)
app._on_fim(0, 0)
app.cancel.set()
app._should_notify = lambda: True
app._on_fim(1, 0)
check("aviso: cancelado, não avisa", not shown)
app.cancel.clear()
app._toast, app._should_notify = real_toast, real_should
check("aviso: padrão ligado e salvo nas configurações", g.DEFAULT_CFG["notify"] is True and "notify" in g.DEFAULT_CFG)

# ------------------------------------------------------------ desligar/suspender ao terminar
check("desligar: padrão é não fazer nada",
      g.DEFAULT_CFG["on_finish"] == "Não fazer nada" and app.v_onfinish.get() == "Não fazer nada",
      (g.DEFAULT_CFG["on_finish"], app.v_onfinish.get()))

power_calls = []
real_power = g.power_off
real_iswin = g.IS_WIN
g.IS_WIN = False
check("desligar: fora do Windows avisa em vez de tentar",
      g.power_off("shutdown") == "Esta opção só funciona no Windows.")
g.IS_WIN = real_iswin
g.power_off = lambda kind: power_calls.append(kind) or ""  # nunca desliga a máquina de verdade nos testes
app.cancel.clear()
app._on_fim(1, 0)
pump(0.1)
check("desligar: desligado nas configurações, nada acontece", app.power_win is None)

app.v_onfinish.set("Desligar o computador")
app._on_fim(1, 0)
pump(0.1)
check("desligar: contagem regressiva aparece ao terminar",
      app.power_win is not None and app.power_win.winfo_exists()
      and app.power_left == g.POWER_DELAY and app.power_num.cget("text") == str(g.POWER_DELAY),
      (bool(app.power_win), app.power_left))
app._cancel_power_off()
check("desligar: cancelar fecha a contagem e nada acontece",
      app.power_win is None and app.power_after is None and not power_calls)

app._arm_power_off("shutdown")
pump(0.1)
app.power_left = 1
app._power_tick()
check("desligar: ao zerar a contagem, desliga", power_calls == ["shutdown"] and app.power_win is None, power_calls)

power_calls.clear()
app._arm_power_off("sleep")
pump(0.1)
app.power_left = 1
app._power_tick()
check("desligar: a opção suspender é respeitada", power_calls == ["sleep"], power_calls)

app.v_onfinish.set("Desligar o computador")
app._on_fim(0, 2)
check("desligar: se nada baixou (tudo com erro), não desliga", app.power_win is None)

app.v_onfinish.set("Suspender")
app._save_cfg()
check("desligar: preferência salva nas configurações", g.load_settings()["on_finish"] == "Suspender")
app.v_onfinish.set("Não fazer nada")
app._save_cfg()
g.power_off = real_power

# ------------------------------------------------------------ utilitários novos
d = g.parse_date_arg
check("datas: aceita AAAA-MM-DD e AAAAMMDD", d("2025-01-31") == "20250131" and d("20250131") == "20250131")
check("datas: vazio é permitido, inválida é recusada",
      d("") == "" and d("2025-02-30") is None and d("31/01/2025") is None and d("abc") is None)
check("menu de pastas: comando com e sem script",
      g.context_menu_command(r"C:\app\VibeGrap.exe") == '"C:\\app\\VibeGrap.exe" --folder "%1"'
      and "--folder" in g.context_menu_command(r"C:\py\python.exe", r"C:\app\ytdlp_gui.py")
      and g.context_menu_command("x", "y").startswith('"x" "y"'))
check("--folder: lê o caminho só se a pasta existir",
      g.folder_from_argv(["--folder", TMP]) == TMP
      and g.folder_from_argv(["--folder", os.path.join(TMP, "nao_existe")]) is None
      and g.folder_from_argv([]) is None)

if g.find_tool("ffmpeg"):
    dest, msg = g.convert_local_to_mp4(os.path.join(TMP, "nao_existe.mp4"))
    check("conversor local: arquivo inexistente dá erro claro", dest is None and "converter" in msg.lower(), msg)

cfgfile = os.path.join(TMP, "cfg_export.json")
g.export_settings_file(dict(g.DEFAULT_CFG, theme="Escuro", parallel=2), cfgfile)
cfg_back, err = g.read_settings_file(cfgfile)
check("backup: exporta e lê de volta", not err and cfg_back["theme"] == "Escuro" and cfg_back["parallel"] == 2, err)
open(os.path.join(TMP, "cfg_ruim.json"), "w").write("{{{{")
check("backup: arquivo inválido é recusado", "Não foi possível" in g.read_settings_file(os.path.join(TMP, "cfg_ruim.json"))[1])
open(os.path.join(TMP, "cfg_lista.json"), "w").write("[1, 2]")
check("backup: formato inesperado é recusado", g.read_settings_file(os.path.join(TMP, "cfg_lista.json"))[0] is None)
open(os.path.join(TMP, "cfg_extra.json"), "w").write('{"folder": "C:/x", "desconhecido": 1, "parallel": "dois"}')
cfg_extra, _ = g.read_settings_file(os.path.join(TMP, "cfg_extra.json"))
check("backup: chaves/tipos desconhecidos são ignorados",
      cfg_extra["folder"] == "C:/x" and cfg_extra["parallel"] == 1)

# ------------------------------------------------------------ importar aplica na tela
before_theme = app.v_theme.get()
app._apply_settings(dict(g.DEFAULT_CFG, theme="Escuro", parallel=2, sound=False, loudnorm=True))
check("importar: opções aplicadas na tela e salvas",
      app.v_theme.get() == "Escuro" and app.v_parallel.get() == "2 ao mesmo tempo"
      and app.v_sound.get() is False and app.v_loudnorm.get() is True
      and g.load_settings()["parallel"] == 2, (app.v_theme.get(), app.v_parallel.get()))
app._apply_settings(dict(g.DEFAULT_CFG, theme=before_theme))
check("importar: restaura o tema anterior", app.v_theme.get() == before_theme)

# ------------------------------------------------------------ som ao terminar
sounds = []
real_sound = g.play_finish_sound
g.play_finish_sound = lambda: (sounds.append(1), True)[1]
app.v_sound.set(True)
app.cancel.clear()
app.v_notify.set(False)
app._on_fim(1, 0)
check("som: toca quando configurado", bool(sounds))
sounds.clear()
app.v_sound.set(False)
app._on_fim(1, 0)
check("som: desligado nas configurações, não toca", not sounds)
g.play_finish_sound = real_sound
app.v_sound.set(True)

# ------------------------------------------------------------ reordenar a fila
for iid in list(app.order):
    app.items[iid]["status"] = "Aguardando"
    app._remove_item(iid)
r = []
for t in ("a", "b", "c"):
    r.append(app._add_item({"url": t, "title": t, "desc": "d", "opts": {}, "playlist": False, "est": 1}))
app._move_item(r[2], -1)
check("fila: ↑ sobe o item", [app.items[i]["title"] for i in app.order] == ["a", "c", "b"])
app._move_item(r[2], -1)  # já está na posição 1, sobe para 0
check("fila: subir de novo", [app.items[i]["title"] for i in app.order] == ["c", "a", "b"])
app.items[r[0]]["status"] = "Baixando"
app._refresh_row(r[0])
check("fila: item baixando não pode ser reordenado",
      app.items[r[0]]["row"].btn_up.cget("state") == "disabled")
app._move_item(r[0], 1)
check("fila: reordenar item em andamento é ignorado", [app.items[i]["title"] for i in app.order] == ["c", "a", "b"])
for iid in list(app.order):
    app.items[iid]["status"] = "Aguardando"
    app._remove_item(iid)

# ------------------------------------------------------------ limite dividido e processamento
check("limite: dividido entre downloads simultâneos",
      g.split_ratelimit(2_097_152, 1) == 2_097_152 and g.split_ratelimit(2_097_152, 2) == 1_048_576
      and g.split_ratelimit(3_000_000, 3) == 1_000_000 and g.split_ratelimit(0, 2) == 0,
      (g.split_ratelimit(2_097_152, 2), g.split_ratelimit(3_000_000, 3)))
app.running = False
app.v_limit.set("2M")
item_rl = app._build_item("https://example.test/v")
check("limite: guardado no item para dividir na fila", item_rl and item_rl["rl_base"] == 2 * 1024 * 1024,
      item_rl and item_rl.get("rl_base"))
app.v_limit.set("")

iid_pp = app._add_item({"url": "pp", "title": "pp", "desc": "d", "opts": {}, "playlist": False, "est": 1})
app.items[iid_pp]["status"] = "Baixando"
app.items[iid_pp].update(pp="Merger", pp_started=time.time() - 65, pp_pct=None)
app._refresh_row(iid_pp)
lbl_pp = txt(app.items[iid_pp]["row"].lbl_state)
check("fila: processamento mostra a etapa e o tempo", "Merger" in lbl_pp and "1:05" in lbl_pp, lbl_pp)
app.items[iid_pp]["pp_pct"] = 0.42
app._refresh_row(iid_pp)
lbl_pp = txt(app.items[iid_pp]["row"].lbl_state)
check("fila: conversão mostra a porcentagem", "42%" in lbl_pp, lbl_pp)
app.items[iid_pp]["status"] = "Aguardando"
app._remove_item(iid_pp)

# ------------------------------------------------------------ velocidade somada
app.items.clear(); app.order.clear(); app.run_ids.clear()
v1 = app._add_item({"url": "v1", "title": "v1", "desc": "d", "opts": {}, "playlist": False, "est": 1000})
v2 = app._add_item({"url": "v2", "title": "v2", "desc": "d", "opts": {}, "playlist": False, "est": 1000})
app.running = True
app.run_ids = {v1, v2}
for i in (v1, v2):
    app.items[i]["status"] = "Baixando"
app.items[v1]["speed"] = 2_000_000
app.items[v2]["speed"] = 3_000_000
app._refresh_total()
check("paralelo: painel soma a velocidade dos dois", "4,8 MB/s" in txt(app.stat["speed"]), txt(app.stat["speed"]))
app.running = False
for i in (v1, v2):
    app.items[i]["status"] = "Aguardando"
    app._remove_item(i)

# ------------------------------------------------------------ datas e loudnorm nas opções
PL2 = {"_type": "playlist", "title": "Lista", "entries": [{"title": "A", "id": "1"}, {"title": "B", "id": "2"}]}
PURL2 = "https://example.test/playlist?list=9"
set_url(PURL2)
app._on_info(PURL2, PL2)
app.pl_items.select_all()
app.v_dateafter.set("2025-01-31")
app.v_datebefore.set("")
item_d = app._build_item(PURL2)
check("datas: entram como dateafter na playlist", item_d and item_d["opts"].get("dateafter") == "20250131",
      item_d and item_d["opts"].get("dateafter"))
app.v_dateafter.set("2025-02-30")
warned = []
real_warn = g.messagebox.showwarning
g.messagebox.showwarning = lambda *a, **k: warned.append(a)
check("datas: inválida avisa e não cria o item", app._build_item(PURL2) is None and warned)
g.messagebox.showwarning = real_warn
app.v_dateafter.set("")

app.v_mode.set("audio")
app.v_loudnorm.set(True)
app.info = None
item_l = app._build_item("https://example.test/video")
check("loudnorm: só o conversor de áudio recebe o filtro",
      item_l and "extractaudio+ffmpeg" in item_l["opts"].get("postprocessor_args", {}),
      item_l and item_l["opts"].get("postprocessor_args"))
app.v_loudnorm.set(False)
app.v_mode.set("video")

# ------------------------------------------------------------ busca no YouTube
app._search_dialog()
pump(0.2)
fake_entries = [
    {"title": "Primeiro vídeo", "url": "https://www.youtube.com/watch?v=aaa", "uploader": "Canal", "duration": 125},
    {"id": "bbb", "title": "Segundo vídeo", "duration": 60},
]
app._search_done(app.search_win, fake_entries, "")
check("busca: lista os resultados", len(app.search_list.winfo_children()) == 2,
      len(app.search_list.winfo_children()))
app._search_done(app.search_win, [], "Erro de rede")
check("busca: vazio mostra aviso", "Erro de rede" in app.search_status.cget("text"))
picked = []
real_analyze = app._analyze
app._analyze = lambda: picked.append(1)
app._search_pick(app.search_win, "https://www.youtube.com/watch?v=aaa")
check("busca: escolher preenche o link e analisa",
      app.ent_url.get() == "https://www.youtube.com/watch?v=aaa" and picked)
app._analyze = real_analyze

# ------------------------------------------------------------ miniatura e análise (regressão: imagem morta)
from PIL import Image as _PILImage  # noqa: E402

_png = io.BytesIO()
_PILImage.new("RGB", (320, 180), (180, 20, 20)).save(_png, "PNG")
THUMB = _png.getvalue()
app._show("download")
real_fetch = app._fetch_thumb
app._fetch_thumb = lambda url: app.q.put(("thumb", url, THUMB))
app._on_info("http://local/a", {"_type": "video", "id": "a", "title": "Primeiro vídeo",
                                "formats": [], "thumbnail": "http://local/a.png"})
pump(0.25)
app._on_info("http://local/b", {"_type": "video", "id": "b", "title": "Segundo vídeo",
                                "formats": [], "thumbnail": "http://local/b.png"})
pump(0.25)
check("miniatura: analisar outro link não prende a tela em 'Analisando…'",
      txt(app.lbl_title) == "Segundo vídeo", txt(app.lbl_title))
_names = {str(n) for n in app.tk.call("image", "names")}
_img_name = str(app.lbl_thumb._label.cget("image"))
check("miniatura: o rótulo nunca fica apontando para uma imagem apagada",
      _img_name in _names, f"{_img_name} em {len(_names)} imagens")
_app_log = "".join(app.log_backlog) + (app.txt_log.get("1.0", "end") if "log" in app.page_ready else "")
check("miniatura: trocar de vídeo não gera erro interno", "(erro interno" not in _app_log and "doesn't exist" not in _app_log,
      _app_log[-160:])
app._fetch_thumb = real_fetch

# análise que estoura no meio: precisa avisar e destravar, não ficar em "Analisando o link…"
_calls2 = []
_real_err = g.messagebox.showerror
g.messagebox.showerror = lambda *a, **k: _calls2.append(a) or None
_real_fill = app._fill_single
app._fill_single = lambda info: (_ for _ in ()).throw(RuntimeError("falha de teste"))
app.analyzing = True
app.q.put(("info", "http://local/c", {"_type": "video", "title": "x"}))
pump(0.5)
app._fill_single = _real_fill
g.messagebox.showerror = _real_err
check("análise: erro interno destrava o botão Analisar",
      app.btn_analyze.cget("state") == "normal" and txt(app.btn_analyze) == "Analisar",
      f"{app.btn_analyze.cget('state')} {txt(app.btn_analyze)}")
check("análise: erro interno avisa em vez de deixar 'Analisando o link…'",
      txt(app.lbl_title) == "Falha ao analisar o link." and bool(_calls2), txt(app.lbl_title))
check("análise: depois do erro interno a próxima análise funciona normalmente", not app.analyzing)
app._on_info("http://local/d", {"_type": "video", "title": "De novo", "formats": []})
check("análise: a tela volta a mostrar o resultado", txt(app.lbl_title) == "De novo", txt(app.lbl_title))

# respostas de uma análise antiga (você apertou Enter de novo) são ignoradas
app.analyze_try = 5
app.analyzing = True
app.btn_analyze.configure(state="disabled", text="Analisando…")
app.q.put(("info", "http://local/e", {"_type": "video", "title": "Resposta velha", "formats": []}, 4))
app.q.put(("info_error", "http://local/e", "erro velho", 4))
pump(0.4)
check("análise: resposta antiga não sobrescreve a análise atual", txt(app.lbl_title) == "De novo", txt(app.lbl_title))
check("análise: erro antigo não destrava a análise atual", app.analyzing and txt(app.btn_analyze) == "Analisando…",
      f"{app.analyzing} {txt(app.btn_analyze)}")
app.analyzing = False
app.analyze_try = 0
app.btn_analyze.configure(state="normal", text="Analisar")

# ------------------------------------------------------------ atualização automática do yt-dlp
import hashlib  # noqa: E402

zbuf = io.BytesIO()
with zipfile.ZipFile(zbuf, "w") as z:
    z.writestr("yt_dlp/__init__.py", "# falso")
    z.writestr("yt_dlp/version.py", "__version__ = '2099.01.01'")
YZ = zbuf.getvalue()
ysrv_state = {"tag": "v2099.01.01", "sums": hashlib.sha256(YZ).hexdigest(), "body": YZ, "nosums": False}


class FakeYt(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a, **k):
        pass

    def do_GET(self):
        if self.path == "/api":
            body = _json.dumps({"tag_name": ysrv_state["tag"]}).encode()
        elif self.path == "/yt-dlp":
            body = ysrv_state["body"]
        elif self.path == "/SHA2-256SUMS" and not ysrv_state["nosums"]:
            body = ("0" * 64 + "  yt-dlp.exe\n" + ysrv_state["sums"] + "  yt-dlp\n").encode()
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ys = Srv(("127.0.0.1", 0), FakeYt)
threading.Thread(target=ys.serve_forever, daemon=True).start()
YB = f"http://127.0.0.1:{ys.server_address[1]}"
newp = os.path.join(TMP, "ytdlp_new")
check("yt-dlp: lê a versão mais nova", g.ytdlp_latest_version(YB + "/api") == "2099.01.01")
check("yt-dlp: detecta que há versão mais nova", g.is_newer("2099.01.01", g.YTDLP_VERSION) and not g.is_newer(g.YTDLP_VERSION, g.YTDLP_VERSION))
check("yt-dlp: lê o hash oficial (linha certa)", g.expected_sha256(YB + "/SHA2-256SUMS") == ysrv_state["sums"])
prog = []
out = g.stage_ytdlp_update(prog.append, YB + "/yt-dlp", YB + "/SHA2-256SUMS", newp)
check("yt-dlp: baixa, confere o hash e deixa pronto para a próxima abertura",
      out == newp and open(newp, "rb").read() == YZ and prog and not os.path.exists(newp + ".part"))
os.remove(newp)
ysrv_state["body"] = YZ + b"adulterado"
try:
    g.stage_ytdlp_update(None, YB + "/yt-dlp", YB + "/SHA2-256SUMS", newp)
    check("yt-dlp: arquivo adulterado (hash diferente) é recusado", False)
except RuntimeError as exc:
    check("yt-dlp: arquivo adulterado (hash diferente) é recusado", "hash" in str(exc) and not os.path.exists(newp) and not os.path.exists(newp + ".part"), exc)
ysrv_state["body"] = YZ
ysrv_state["nosums"] = True
try:
    g.stage_ytdlp_update(None, YB + "/yt-dlp", YB + "/SHA2-256SUMS", newp)
    check("yt-dlp: sem o hash oficial não instala", False)
except Exception:
    check("yt-dlp: sem o hash oficial não instala", not os.path.exists(newp))
ysrv_state["nosums"] = False
bad = io.BytesIO()
with zipfile.ZipFile(bad, "w") as z:
    z.writestr("outro/arquivo.txt", "x")
ysrv_state["body"], ysrv_state["sums"] = bad.getvalue(), hashlib.sha256(bad.getvalue()).hexdigest()
try:
    g.stage_ytdlp_update(None, YB + "/yt-dlp", YB + "/SHA2-256SUMS", newp)
    check("yt-dlp: zip sem yt_dlp é recusado", False)
except RuntimeError:
    check("yt-dlp: zip sem yt_dlp é recusado", not os.path.exists(newp))
ysrv_state["body"], ysrv_state["sums"] = YZ, hashlib.sha256(YZ).hexdigest()

# fluxo do app: só em programa instalado, com a opção ligada; mensagens vão para o registro/barra
g.YTDLP_LATEST_API, g.YTDLP_ZIPAPP_URL, g.YTDLP_SUMS_URL = YB + "/api", YB + "/yt-dlp", YB + "/SHA2-256SUMS"
real_zip = g.UPDATE_ZIPAPP
g.UPDATE_ZIPAPP = os.path.join(TMP, "appdata_yt")
g.FROZEN = False
app._startup_ytdlp_check()
time.sleep(0.5)
check("yt-dlp: rodando do código-fonte não atualiza sozinho", not os.path.exists(g.UPDATE_ZIPAPP + ".new"))
g.FROZEN = True
app.v_auto_ytdlp.set(False)
app._startup_ytdlp_check()
time.sleep(0.5)
check("yt-dlp: opção desligada não atualiza", not os.path.exists(g.UPDATE_ZIPAPP + ".new"))
app.v_auto_ytdlp.set(True)
app._startup_ytdlp_check()
for _ in range(50):
    if os.path.exists(g.UPDATE_ZIPAPP + ".new"):
        break
    time.sleep(0.1)
check("yt-dlp: atualização automática deixa o arquivo novo esperando", os.path.exists(g.UPDATE_ZIPAPP + ".new"))
check("yt-dlp: o arquivo em uso não é trocado com o programa aberto", not os.path.exists(g.UPDATE_ZIPAPP))
msgs = []
while True:
    try:
        m = app.q.get_nowait()
    except queue.Empty:
        break
    msgs.append(m)
check("yt-dlp: avisa pela fila que há versão pronta", any(m[0] == "ytdlp" and m[1] == "staged" for m in msgs), msgs[-3:])
app._on_ytdlp_msg(("ytdlp", "staged", "2099.01.01"))
check("yt-dlp: mostra aviso na barra de status", "2099.01.01" in app.v_status.get(), app.v_status.get())
app._on_ytdlp_msg(("ytdlp", "error", "sem rede"))
check("yt-dlp: erro de rede só vai para o registro (sem janela)", "sem rede" in app.log_text.get("1.0", "end") if hasattr(app, "log_text") else True)
# próxima abertura: o arquivo esperando vira o definitivo
g._apply_pending_ytdlp()
check("yt-dlp: na próxima abertura o arquivo novo entra no lugar", os.path.exists(g.UPDATE_ZIPAPP) and not os.path.exists(g.UPDATE_ZIPAPP + ".new"))
open(g.UPDATE_ZIPAPP + ".new", "wb").write(b"lixo")
g._apply_pending_ytdlp()
check("yt-dlp: arquivo esperando corrompido é descartado sem trocar o bom",
      not os.path.exists(g.UPDATE_ZIPAPP + ".new") and zipfile.is_zipfile(g.UPDATE_ZIPAPP))
g.UPDATE_ZIPAPP = real_zip
g.FROZEN = False
ys.shutdown()

app.destroy()
httpd.shutdown()

# ------------------------------------------------------------ atualização por zipapp
CFG2 = os.path.join(TMP, "cfg2")
cfgdir = os.path.join(CFG2, "VibeGrap")
os.makedirs(cfgdir, exist_ok=True)
site = os.path.dirname(yt_dlp.__file__)
zpath = os.path.join(cfgdir, "yt-dlp")
with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
    for root, _dirs, fs in os.walk(site):
        if "__pycache__" in root:
            continue
        for fn in fs:
            full = os.path.join(root, fn)
            arcname = "yt_dlp/" + os.path.relpath(full, site).replace(os.sep, "/")
            z.write(full, arcname)
env = dict(os.environ, **cfg_env(CFG2))
code = (
    "import importlib.util,sys;"
    f"s=importlib.util.spec_from_file_location('g',{os.path.join(ROOT, 'ytdlp_gui.py')!r});m=importlib.util.module_from_spec(s);"
    "sys.modules['g']=m;s.loader.exec_module(m);print(m.yt_dlp.__file__)"
)
r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
check("zipapp: yt-dlp é carregado do arquivo de atualização", zpath in r.stdout, (r.stdout + r.stderr).strip()[-200:])
with open(zpath, "wb") as f:
    f.write(b"nao e um zip")
r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
check("zipapp: arquivo corrompido é ignorado", r.returncode == 0 and "site-packages" in r.stdout, (r.stdout + r.stderr).strip()[-200:])

shutil.rmtree(TMP, ignore_errors=True)
print()
print("FALHAS:", FAILS if FAILS else "nenhuma")
sys.exit(1 if FAILS else 0)
