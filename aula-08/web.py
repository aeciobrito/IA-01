import json
import requests
import sqlite3
from flask import Flask, jsonify, request

app = Flask(__name__)
OLLAMA_API_URL = "http://localhost:11434/api/generate"
MODELO_LLM = "gemma4:e2b"
DB_MEMORIA = "memoria_chat.db"
SYSTEM_PROMPT = """
    Você é o TitTutor, um professore de Python e Banco de Dados do Senac Lapa Tito.
    Responda em português de forma objetiva (máximo, 3 frases).
    Leve em consideração as mensagens anteriores do aluno.
"""

with sqlite3.connect(DB_MEMORIA) as conn:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessoes_chat(
        session_id TEXT PRIMARY KEY,
        mensagens TEXT NOT NULL,
        atualizado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

def carregar_mensagens(session_id):
    with sqlite3.connect(DB_MEMORIA) as conn:
        cur = conn.cursor()
        cur.execute("SELECT mensagens FROM sessoes_chat WHERE session_id = ?", (session_id,))
        linha = cur.fetchone()
        if not linha or not linha[0]:
            return []
        try:
            return json.loads(linha[0])
        except json.JSONDecodeError:
            return []

def salvar_mensagens(session_id, mensagens):
    with sqlite3.connect(DB_MEMORIA) as conn:
        conn.execute(
            """
                INSERT INTO sessoes_chat (session_id, mensagens)
                VALUES (?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    mensagens = excluded.mensagens,
                    atualizado_em = CURRENT_TIMESTAMP
            """, (session_id, mensagens)
        )

def chamar_ollama(mensagem):
    mensagem = SYSTEM_PROMPT + mensagem
    try:
       resp = requests.post(
           OLLAMA_API_URL,
           json={
               "model": MODELO_LLM,
               "prompt": mensagem,
               "stream": False
           },
           timeout=90
       )
    except requests.exceptions.Timeout:
        return None, { "etapa": "ollama", "erro": "Tempo limite de atingido."}, 503
    except requests.exceptions.RequestException as e:
        return None, { "etapa": "ollama", "erro": f"Erro de conexão com Ollama em {OLLAMA_API_URL}"}, 503
    
    if resp.status_code != 200:
        return None, { "etapa": "ollama", "erro": f"O Ollama returnou HTTP {resp.status_code}"}, 502
    
    try:        
        texto = resp.json().get("response")
    except ValueError:
        return None, { "etapa": "ollama", "erro": "A resposta do Ollama não foi um JSON válido"}, 502
    
    if not texto:        
        return None, { "etapa": "ollama", "erro": "Resposta vazia"}, 502
        
    return texto, None, 200


@app.route("/api/chat", methods=["POST"])
def chat():
    dados = request.get_json(silent=True) or {}
    session_id = dados.get("session_id", "aluno_padrao")
    pergunta = dados.get("pergunta")

    if not pergunta:
        return jsonify({
            "etapa": "validacao_entrada",
            "erro": "Evnvie um JSON válido com o campo 'pergunta'!"
        })
    
    # 1. CARREGAR SOMENTE HISTÓRICO ANTERIOR
    historico = carregar_mensagens(session_id)

    # 2. Limitar a janela de sessão para não estourar a memória
    janela = historico[-4:]

    prompt_final = f"histirco: {janela} \n pergunta atual: {pergunta}"

    # 3. Caputrar resposta da LLM    
    resposta, erro, status_http = chamar_ollama(prompt_final)

    if erro:
        return jsonify(erro), status_http
    
    # 4. GRAVA SOMENTE PERGUNTA DO USUÁRIO E RESPOSTA DA IA
    historico.append({"usuario": pergunta, "resposta": resposta})
    salvar_mensagens(session_id, json.dumps(historico, ensure_ascii=False))
    
    # 5. Retorna a resposta para o usuário
    return jsonify({
        "pergunta": pergunta,
        "resposta": resposta
    }), 200

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)