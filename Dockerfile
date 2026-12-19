# Base: imagem pronta do Local Bot API Server (Alpine, binário já compilado).
# Nada de compilar o tdlib: o build cai de ~15 min pra ~1-2 min.
FROM aiogram/telegram-bot-api:latest

# Python + ffmpeg + Node (runtime JS que o yt-dlp usa pro YouTube; o deno não roda em Alpine)
RUN apk add --no-cache python3 py3-pip ffmpeg nodejs

WORKDIR /app
COPY requirements.txt .
# yt-dlp sem versão fixa: todo deploy pega a mais nova (X e YouTube mudam a API interna direto)
RUN pip install --no-cache-dir --break-system-packages -U -r requirements.txt

COPY *.py start.sh ./
RUN chmod +x start.sh && ln -sf /usr/bin/python3 /usr/local/bin/python

# a imagem base tem um entrypoint próprio; aqui quem manda é o start.sh
ENTRYPOINT []
CMD ["./start.sh"]
