import os
import re
import time
import math
import random
import logging
import threading
from collections import Counter

from flask import Flask
import telebot

# CONFIGURAÇÃO
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

if not TOKEN:
    raise RuntimeError("Falta configurar TELEGRAM_BOT_TOKEN no Render.")

app = Flask(__name__)
bot = telebot.TeleBot(TOKEN)

N_SIMULACOES = 20000
LINHA_OVER = 2.5   # Over/Under 2.5 (jogos reais)


@app.route("/")
def home():
    return "Robô FC 24 online! 🤖⚽", 200


def calcular_probabilidades_implicitas(odds):
    if any(odd <= 1.0 for odd in odds.values()):
        raise ValueError("As odds devem ser superiores a 1.00.")
