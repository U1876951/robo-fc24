import os
import re
import time
import math
import random
import logging
import threading
from datetime import datetime, timedelta
from collections import Counter

import requests
from flask import Flask
import telebot

# CONFIGURAÇÃO
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
API_FOOTBALL_KEY = os.getenv("API_FOOTBALL_KEY")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

if not TOKEN:
    raise RuntimeError("Falta configurar TELEGRAM_BOT_TOKEN no Render.")

app = Flask(__name__)
bot = telebot.TeleBot(TOKEN)

N_SIMULACOES = 20000
LINHA_OVER = 2.5
API_URL = "https://v3.football.api-sports.io"
FUSO = "Europe/Lisbon"
_cache_jogos = {}  # data -> (timestamp, lista de jogos)


@app.route("/")
def home():
    return "Robô FC 24 online! 🤖⚽", 200


# ---------- API-FOOTBALL ----------
def api_get(caminho, params):
    if not API_FOOTBALL_KEY:
        raise ValueError("Falta configurar API_FOOTBALL_KEY no Render.")
    r = requests.get(
        f"{API_URL}/{caminho}",
        headers={"x-apisports-key": API_FOOTBALL_KEY},
        params=params,
        timeout=20,
    )
    r.raise_for_status()
    dados = r.json()
    erros = dados.get("errors")
    if erros:
        raise ValueError(f"API-Football: {erros}")
    return dados.get("response", [])


def jogos_do_dia(data):
    agora = time.time()
    if data in _cache_jogos and agora - _cache_jogos[data][0] < 600:
        return _cache_jogos[data][1]
    jogos = api_get("fixtures", {"date": data, "timezone": FUSO})
    _cache_jogos[data] = (agora, jogos)
    return jogos


def procurar_jogo(termos):
    termos = [t.lower() for t in termos if t]
    hoje = datetime.utcnow().date()
    for delta in (0, 1):
        data = (hoje + timedelta(days=delta)).isoformat()
        for j in jogos_do_dia(data):
            casa = j["teams"]["home"]["name"].lower()
            fora = j["teams"]["away"]["name"].lower()
            if all(t in casa or t in fora for t in termos):
                return j
    return None


def buscar_odds(fixture_id):
    resp = api_get("odds", {"fixture": fixture_id})
    if not resp:
        raise ValueError("A API não tem odds para este jogo.")

    opcoes = {}  # nome da casa (minúsculas) -> (odds, nome)
    for casa_ap in resp[0].get("bookmakers", []):
        x12, ou = None, None
        for aposta in casa_ap.get("bets", []):
            if aposta["id"] == 1:
                v = {i["value"]: float(i["odd"]) for i in aposta["values"]}
                if {"Home", "Draw", "Away"} <= set(v):
                    x12 = (v["Home"], v["Draw"], v["Away"])
            elif aposta["id"] == 5:
                v = {i["value"]: float(i["odd"]) for i in aposta["values"]}
                if "Over 2.5" in v and "Under 2.5" in v:
                    ou = (v["Over 2.5"], v["Under 2.5"])
        if x12 and ou:
            nome = casa_ap.get("name", "?")
            opcoes[nome.lower()] = (x12 + ou, nome)

    if not opcoes:
        raise ValueError("Sem odds 1X2 + Over/Under 2.5 para este jogo.")

    # Preferência: 1xBet, depois Bet365, depois a primeira disponível
    for pref in ("1xbet", "bet365"):
        for chave, valor in opcoes.items():
            if pref in chave:
                return valor
    return next(iter(opcoes.values()))


# ---------- MODELO ----------
def calcular_probabilidades_implicitas(odds):
    if any(odd <= 1.0 for odd in odds.values()):
        raise ValueError("As odds devem ser superiores a 1.00.")
    brutas = {k: 1.0 / v for k, v in odds.items()}
    total = sum(brutas.values())
    justas = {k: v / total for k, v in brutas.items()}
    margem = (total - 1.0) * 100
    return justas, margem


def sortear_poisson(lam):
    limite = math.exp(-lam)
    produto = 1.0
    golos = 0
    while produto > limite:
        produto *= random.random()
        if produto > limite:
            golos += 1
    return golos


def simular(lam_casa, lam_fora):
    placares = Counter()
    over = 0
    for _ in range(N_SIMULACOES):
        casa = sortear_poisson(lam_casa)
        fora = sortear_poisson(lam_fora)
        placares[(casa, fora)] += 1
        if casa + fora > LINHA_OVER:
            over += 1
    return placares, over / N_SIMULACOES


def analisar(odd_casa, odd_empate, odd_fora, odd_over, odd_under, titulo):
    odds = {"home": odd_casa, "draw": odd_empate, "away": odd_fora}
    justas, margem = calcular_probabilidades_implicitas(odds)

    if odd_over <= 1 or odd_under <= 1:
        raise ValueError("Odds Over/Under inválidas.")

    p_empate = justas["draw"]
    lam_total = 2.7 + ((0.27 - p_empate) * 3.0)
    lam_total = max(1.5, min(4.0, lam_total))

    forca_casa = justas["home"] + 0.5 * justas["draw"]
    forca_fora = justas["away"] + 0.5 * justas["draw"]
    soma = forca_casa + forca_fora
    lam_casa = lam_total * forca_casa / soma
    lam_fora = lam_total * forca_fora / soma

    placares, p_over = simular(lam_casa, lam_fora)
    p_under = 1 - p_over
    ev_over = (p_over * odd_over - 1) * 100
    ev_under = (p_under * odd_under - 1) * 100

    top3 = sorted(placares.items(), key=lambda x: x[1], reverse=True)[:3]
    res = ""
    for (c, f), q in top3:
        res += f"   {c}-{f} ({q / N_SIMULACOES * 100:.1f}%)\n"

    return (
        f"{titulo}\n\n"
        f"🎯 *PROBABILIDADES 1X2*\n"
        f"Casa: {justas['home']*100:.1f}%\n"
        f"Empate: {justas['draw']*100:.1f}%\n"
        f"Fora: {justas['away']*100:.1f}%\n"
        f"Margem das odds: {margem:.1f}%\n\n"
        f"📈 *GOLOS ESPERADOS*\n"
        f"Casa: {lam_casa:.2f}\n"
        f"Fora: {lam_fora:.2f}\n"
        f"Total: {lam_total:.2f}\n\n"
        f"🏆 *TOP 3 PLACARES*\n{res}\n"
        f"🎲 *OVER / UNDER {LINHA_OVER}*\n"
        f"Over: {p_over*100:.1f}%\n"
        f"Under: {p_under*100:.1f}%\n\n"
        f"💎 *VALUE BET (+EV)*\n"
        f"Over EV: {ev_over:+.1f}%\n"
        f"Under EV: {ev_under:+.1f}%\n\n"
        "ℹ️ Simulação matemática baseada nas odds. "
        "Não usa estatísticas reais das equipas. "
        "EV positivo não garante lucro."
    )


# ---------- TELEGRAM ----------
@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    texto = (
        "🤖 *Olá! Sou o Robô FC 24.*\n\n"
        "*Modo automático:* envie as equipas\n"
        "`Newcastle, Manchester United`\n"
        "(ou só uma equipa: `Newcastle`). Procuro o jogo de hoje "
        "ou amanhã e trago as odds sozinho.\n\n"
        "*Modo manual:* envie 5 odds\n"
        "`Casa, Empate, Fora, Over, Under`\n"
        "`1.445, 4.57, 3.43, 2.025, 1.825`\n\n"
        "⚽ Estou pronto para analisar!"
    )
    bot.reply_to(message, texto, parse_mode="Markdown")


@bot.message_handler(func=lambda message: bool(message.text))
def processar(message):
    try:
        texto = message.text.strip()
        partes = [p for p in re.split(r"[,\s;]+", texto) if p]

        # Modo manual: 5 números
        if len(partes) == 5 and all(
            re.fullmatch(r"\d+(\.\d+)?", p) for p in partes
        ):
            o = list(map(float, partes))
            bot.reply_to(message, "⏳ A simular 20.000 jogos...")
            resposta = analisar(*o, "⚽ *ANÁLISE DO JOGO*")
            bot.reply_to(message, resposta, parse_mode="Markdown")
            return

        # Modo automático: nomes de equipas
        termos = [t.strip() for t in re.split(r"[,]|\bvs\b|\bx\b", texto,
                                              flags=re.IGNORECASE)]
        termos = [t for t in termos if t]
        if not termos or len(termos) > 2:
            bot.reply_to(
                message,
                "❌ Envie as equipas (ex: Newcastle, Manchester United) "
                "ou 5 odds (Casa, Empate, Fora, Over, Under)."
            )
            return

        bot.reply_to(message, "🔎 A procurar o jogo...")
        jogo = procurar_jogo(termos)
        if not jogo:
            bot.reply_to(
                message,
                "❌ Não encontrei esse jogo hoje nem amanhã. "
                "Confirme os nomes (em inglês) ou envie as 5 odds."
            )
            return

        casa = jogo["teams"]["home"]["name"]
        fora = jogo["teams"]["away"]["name"]
        odds, casa_ap = buscar_odds(jogo["fixture"]["id"])

        bot.reply_to(message, f"⏳ {casa} vs {fora}: a simular...")
        titulo = f"⚽ *{casa} vs {fora}*\n📚 Odds de: {casa_ap}"
        resposta = analisar(*odds, titulo)
        bot.reply_to(message, resposta, parse_mode="Markdown")

    except ValueError as erro:
        bot.reply_to(message, f"❌ {erro}")

    except requests.RequestException:
        logging.exception("Erro na API-Football")
        bot.reply_to(message, "❌ Erro ao contactar a API-Football. "
                              "Tente mais tarde.")

    except Exception:
        logging.exception("Erro ao processar mensagem")
        bot.reply_to(message, "❌ Ocorreu um erro. Tente novamente.")


def iniciar_bot():
    while True:
        try:
            logging.info("A iniciar o Telegram...")
            bot.infinity_polling(
                skip_pending=True,
                timeout=20,
                long_polling_timeout=20
            )
        except Exception:
            logging.exception("Erro no Telegram. Nova tentativa em 5 segundos.")
            time.sleep(5)


if __name__ == "__main__":
    threading.Thread(target=iniciar_bot, daemon=True).start()
    porta = int(os.environ.get("PORT", "10000"))
    logging.info("Robô FC 24 a iniciar...")
    app.run(host="0.0.0.0", port=porta)
