import json
import sqlite3
import requests
from flask import Flask, jsonify, request, send_from_directory

app = Flask(__name__)

DB_PATH = "_bancoDeDados/hospedagem/hospedagem.db"
OLLAMA_URL = "http://localhost:11434/api/generate"
MODELO = "gemma4:e4b"

SYSTEM_PROMPT = """Você é o TitoBot, assistente virtual inteligente e cordial da Pousada Chalés da Serra (localizada no Senac Lapa Tito).
Siga estritamente as informações oficiais abaixo:
- Endereço: Rua Tito, 54 - Lapa, São Paulo - SP.
- Horário de Atendimento: 24h, incluindo domingos e feriados.
- Hospedagem: Ambiente familiar, com quartos confortáveis e serviço de limpeza diária.

Diretrizes de resposta:
1. Responda em português do Brasil com no máximo 3 frases claras e objetivas.
2. Nunca invente promoções ou dados que não estejam nos resultados reais retornados do banco de dados.
3. Se a lista de dados vier vazia, informe educadamente que não encontrou o item solicitado.
4. Se perguntarem algo fora do contexto da hospedagem, diga educadamente que só pode responder sobre a Pousada Chalés da Serra."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS Usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    senha_hash TEXT NOT NULL,
    perfil INTEGER NOT NULL, -- 0=Cliente, 1=Recepcionista, 2=Gerente, 3=System
    discriminator TEXT NOT NULL CHECK (discriminator IN ('Cliente', 'Recepcionista', 'Gerente', 'System', 'UsuarioSistema')),
    rg TEXT UNIQUE,
    endereco TEXT,
    bairro TEXT,
    cidade TEXT,
    estado TEXT CHECK (estado IS NULL OR LENGTH(estado) = 2),
    cep TEXT,
    data_nascimento TEXT,
    turno TEXT,
    setor TEXT
);

CREATE TABLE IF NOT EXISTS Telefones (
    cliente_id INTEGER NOT NULL,
    telefone TEXT NOT NULL,
    tipo TEXT NOT NULL DEFAULT 'Celular',
    PRIMARY KEY (cliente_id, telefone),
    CONSTRAINT fk_telefones_clientes
        FOREIGN KEY (cliente_id) REFERENCES Usuarios (id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS Chales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    localizacao TEXT NOT NULL,
    capacidade INTEGER NOT NULL CHECK (capacidade > 0),
    valor_alta_estacao REAL NOT NULL CHECK (valor_alta_estacao > 0),
    valor_baixa_estacao REAL NOT NULL CHECK (valor_baixa_estacao > 0)
);

CREATE TABLE IF NOT EXISTS Itens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    descricao TEXT
);

CREATE TABLE IF NOT EXISTS Chale_Itens (
    chale_id INTEGER NOT NULL,
    item_id INTEGER NOT NULL,
    PRIMARY KEY (chale_id, item_id),
    CONSTRAINT fk_chaleitens_chales
        FOREIGN KEY (chale_id) REFERENCES Chales (id)
        ON DELETE CASCADE,
    CONSTRAINT fk_chaleitens_itens
        FOREIGN KEY (item_id) REFERENCES Itens (id)
        ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS Servicos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nome TEXT NOT NULL UNIQUE,
    valor REAL NOT NULL CHECK (valor >= 0)
);

CREATE TABLE IF NOT EXISTS Hospedagens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cliente_id INTEGER NOT NULL,
    chale_id INTEGER NOT NULL,
    recepcionista_id INTEGER,
    estado TEXT NOT NULL DEFAULT 'Aberta',
    data_inicio TEXT NOT NULL,
    data_fim TEXT NOT NULL,
    qtd_pessoas INTEGER NOT NULL CHECK (qtd_pessoas > 0),
    desconto REAL NOT NULL DEFAULT 0.00 CHECK (desconto >= 0.00 AND desconto <= 100.00),
    valor_final REAL,
    CONSTRAINT fk_hospedagens_clientes
        FOREIGN KEY (cliente_id) REFERENCES Usuarios (id)
        ON DELETE RESTRICT,
    CONSTRAINT fk_hospedagens_recepcionistas
        FOREIGN KEY (recepcionista_id) REFERENCES Usuarios (id)
        ON DELETE SET NULL,
    CONSTRAINT fk_hospedagens_chales
        FOREIGN KEY (chale_id) REFERENCES Chales (id)
        ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS Hospedagem_Servicos (
    hospedagem_id INTEGER NOT NULL,
    servico_id INTEGER NOT NULL,
    data_servico TEXT NOT NULL,
    valor_servico REAL NOT NULL CHECK (valor_servico >= 0),
    PRIMARY KEY (hospedagem_id, servico_id, data_servico),
    CONSTRAINT fk_hospserv_hospedagens
        FOREIGN KEY (hospedagem_id) REFERENCES Hospedagens (id)
        ON DELETE CASCADE,
    CONSTRAINT fk_hospserv_servicos
        FOREIGN KEY (servico_id) REFERENCES Servicos (id)
        ON DELETE RESTRICT
);
"""

# Exemplos Few-Shot (Aula 003) ensinando nomes exatos de colunas e padrão LIKE no SQLite
EXEMPLOS_FEW_SHOT = """Exemplos de como converter perguntas em SQL válido para este banco:

Filtrar chalés por capacidade mínima e comparar tarifas:
SELECT *
FROM Chales
WHERE capacidade >= 4
ORDER BY valor_baixa_estacao ASC;

"""


def chamar_ollama(prompt: str, temperatura: float = 0.2):
    """Envia o prompt ao Ollama tratando falhas de rede, timeout e JSON inválido."""
    try:
        resp = requests.post(
            OLLAMA_URL,
            json={
                "model": MODELO,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": temperatura}
            },
            timeout=120
        )
    except requests.exceptions.Timeout:
        return None, {
            "etapa": "ollama",
            "erro": "Tempo limite (timeout) ao aguardar resposta do Ollama."
        }, 503
    except requests.exceptions.RequestException as e:
        return None, {
            "etapa": "ollama",
            "erro": f"Não foi possível conectar ao Ollama em {OLLAMA_URL}: {str(e)}"
        }, 503

    if resp.status_code != 200:
        return None, {
            "etapa": "ollama",
            "erro": f"O Ollama retornou HTTP {resp.status_code}. Verifique se o modelo '{MODELO}' está instalado.",
            "detalhes": resp.text
        }, 502

    try:
        texto = (resp.json().get("response") or "").strip()
    except ValueError:
        return None, {
            "etapa": "ollama",
            "erro": "A resposta do Ollama não veio em JSON válido."
        }, 502

    if not texto:
        return None, {
            "etapa": "ollama",
            "erro": "O Ollama retornou uma resposta vazia."
        }, 502

    return texto, None, 200


def gerar_sql(pergunta: str):
    """Gera uma consulta SQL SELECT usando Schema + Few-Shot Prompting."""
    instrucao = f"""Você é um tradutor de linguagem natural para SQL (SQLite).
Com base exclusivamente no esquema e nos exemplos abaixo, gere APENAS uma consulta SQL SELECT válida em uma única linha.
Não use blocos de código Markdown nem texto explicativo.

Esquema do Banco:
{SCHEMA}

{EXEMPLOS_FEW_SHOT}
Pergunta: {pergunta}
SQL:"""

    resposta, erro, status_http = chamar_ollama(instrucao, temperatura=0.1)
    if erro:
        return None, erro, status_http

    sql_limpo = resposta.replace("```sql", "").replace("```", "").strip()
    return sql_limpo, None, 200


def executar_consulta(sql: str):
    """Executa uma consulta SELECT no SQLite oficial da Pousada."""
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        cur.execute(sql)
        return [dict(r) for r in cur.fetchall()]


@app.route("/api/status", methods=["GET"])
def status():
    return jsonify({
        "status": "ok",
        "app": "Pousada - Text-to-SQL API",
        "banco": DB_PATH,
        "modelo": MODELO
    }), 200


@app.route("/api/chat", methods=["POST"])
def rota_ollama():
    # 1. Validação dos dados enviados pelo cliente
    dados = request.get_json(silent=True) or {}
    pergunta = str(dados.get("pergunta", "")).strip()

    if not pergunta:
        return jsonify({
            "etapa": "validacao_entrada",
            "erro": "Envie um JSON válido com o campo 'pergunta' preenchido."
        }), 400

    # 2. Geração da query SQL pelo modelo usando Few-Shot
    sql_gerado, erro_sql_llm, status_http = gerar_sql(pergunta)
    if erro_sql_llm:
        return jsonify(erro_sql_llm), status_http

    # 3. Trava de segurança: apenas comandos de leitura (SELECT)
    if not sql_gerado.upper().startswith("SELECT"):
        return jsonify({
            "etapa": "validacao_sql",
            "erro": "Por segurança, apenas consultas SELECT são permitidas.",
            "sql_gerado": sql_gerado
        }), 400

    # 4. Execução no SQLite capturando erros de sintaxe, tabela ou coluna inexistente
    try:
        dados_banco = executar_consulta(sql_gerado)
    except sqlite3.Error as e:
        return jsonify({
            "etapa": "execucao_sqlite",
            "erro": "A query SQL gerada pelo modelo falhou ao ser executada no SQLite.",
            "sql_gerado": sql_gerado,
            "detalhes_sqlite": str(e)
        }), 422

    # 5. Formulação da resposta amigável com a persona do TitoBot
    dados_json = json.dumps(dados_banco, ensure_ascii=False)
    prompt_completo = (
        f"{SYSTEM_PROMPT}\n\n"
        f"Pergunta do cliente: {pergunta}\n"
        f"Dados reais retornados do banco: {dados_json}\n"
        f"Resposta:"
    )

    resposta_final, erro_resp_llm, status_http = chamar_ollama(prompt_completo, temperatura=0.2)
    if erro_resp_llm:
        erro_resp_llm["sql_executado"] = sql_gerado
        erro_resp_llm["dados_banco"] = dados_banco
        return jsonify(erro_resp_llm), status_http

    return jsonify({
        "pergunta": pergunta,
        "sql_executado": sql_gerado,
        "total_registros": len(dados_banco),
        "dados_banco": dados_banco,
        "resposta": resposta_final
    }), 200

@app.route("/", methods=["GET"])
def index():
    return send_from_directory(".", "index.html")

if __name__ == "__main__":
    print(f"Iniciando API da Pousada em http://localhost:5000 (Modelo: {MODELO})")
    app.run(host="0.0.0.0", port=5000, debug=True)