import atexit
import json
import logging
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

CAMINHO_DB = Path("data/catalogo.db")
INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg.IntegrityError)
logger = logging.getLogger(__name__)

# Uma conexao aberta por pool e reaproveitada entre as consultas da aplicacao,
# em vez de pagar handshake e autenticacao a cada `conexao()`.
POOL_MIN_CONEXOES = 1
POOL_MAX_CONEXOES = 8
POOL_ESPERA_SEGUNDOS = 10.0

_pool_postgresql: tuple[str, object] | None = None
_trava_pool = threading.Lock()


class _PostgresConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, query, parametros=()):
        query = re.sub(r"\?", "%s", query)
        return self._connection.execute(query, parametros)


def _url_postgresql() -> str | None:
    url = os.getenv("DATABASE_URL", "").strip()
    if not url:
        return None
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    return url


def usando_postgresql() -> bool:
    return _url_postgresql() is not None


def _valor_json(valor):
    """JSONB no PostgreSQL, texto JSON no SQLite de teste."""
    if usando_postgresql():
        from psycopg.types.json import Jsonb

        return Jsonb(valor if valor is not None else {})
    return json.dumps(valor, ensure_ascii=False, default=str)


def _obter_pool_postgresql(url_postgresql: str):
    """Pool unico por processo; None quando psycopg-pool nao esta instalado."""
    global _pool_postgresql
    atual = _pool_postgresql
    if atual is not None and atual[0] == url_postgresql:
        return atual[1]
    with _trava_pool:
        atual = _pool_postgresql
        if atual is not None and atual[0] == url_postgresql:
            return atual[1]
        if atual is not None:
            # Outra DATABASE_URL (os testes trocam de schema): o pool antigo
            # aponta para o banco errado e nao pode ser reaproveitado.
            atual[1].close()
            _pool_postgresql = None
        try:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
        except ImportError:
            logger.warning(
                "psycopg-pool indisponivel; abrindo uma conexao nova por consulta"
            )
            return None
        pool = ConnectionPool(
            url_postgresql,
            min_size=POOL_MIN_CONEXOES,
            max_size=POOL_MAX_CONEXOES,
            timeout=POOL_ESPERA_SEGUNDOS,
            kwargs={"row_factory": dict_row},
            open=False,
        )
        # Abre em segundo plano: o banco fora do ar no boot nao impede a
        # aplicacao de subir, e a primeira consulta ja espera a conexao.
        pool.open(wait=False)
        _pool_postgresql = (url_postgresql, pool)
        atexit.register(pool.close)
        logger.info(
            "Pool PostgreSQL iniciado (min=%s, max=%s)",
            POOL_MIN_CONEXOES,
            POOL_MAX_CONEXOES,
        )
    return pool


def _usar_sqlite_de_teste() -> bool:
    """SQLite existe apenas para a suite de testes, nunca para a aplicacao.

    Em desenvolvimento e producao o banco e sempre o PostgreSQL apontado por
    DATABASE_URL; o compose e o Render definem essa variavel.
    """
    return os.getenv("APP_TESTES_SQLITE", "").strip() == "1"


@contextmanager
def conexao():
    url_postgresql = _url_postgresql()
    if url_postgresql:
        pool = _obter_pool_postgresql(url_postgresql)
        if pool is not None:
            with pool.connection() as connection:
                yield _PostgresConnection(connection)
            return

        from psycopg.rows import dict_row

        with psycopg.connect(url_postgresql, row_factory=dict_row) as connection:
            yield _PostgresConnection(connection)
        return

    if not _usar_sqlite_de_teste():
        raise RuntimeError(
            "Defina DATABASE_URL com a URL do PostgreSQL. "
            "A aplicacao nao usa mais SQLite em execucao normal."
        )

    CAMINHO_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(CAMINHO_DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def iniciar_banco():
    """Cria/atualiza o esquema e registra a versao aplicada."""
    _iniciar_banco_legado()
    from app import migracoes

    migracoes.aplicar()


def _iniciar_banco_legado():
    if not usando_postgresql() and not _usar_sqlite_de_teste():
        raise RuntimeError(
            "Defina DATABASE_URL com a URL do PostgreSQL. "
            "A aplicacao nao usa mais SQLite em execucao normal."
        )
    if usando_postgresql():
        _iniciar_banco_postgresql()
        _migrar_paginas_oficiais_legadas()
        _migrar_usuarios()
        _migrar_identidade_externa()
        _migrar_criadoras()
        _migrar_busca_provedores()
        _migrar_busca_execucao()
        _migrar_leak_reports()
        _migrar_candidatos_revisao()
        _migrar_plano_usuario()
        _migrar_escada_declaracao()
        _migrar_reupload()
        _migrar_tipo_fonte()
        _migrar_dominios_admin()
        _migrar_atividade()
        _migrar_coleta()
        _migrar_consentimento()
        _migrar_referencias()
        _migrar_candidatos_imagem()
        _migrar_validacao_imagem()
        _migrar_rosto()
        _migrar_perfil_resolucao()
        _migrar_descoberta_contas()
        _migrar_estrategia_busca()
        _criar_tabelas_fase_r()
        _migrar_fase_r()
        _migrar_avisos_resultado()
        _migrar_derrubadas()
        _semear_planos()
        purgar_auditoria()
        try:
            with conexao() as conn:
                conn.execute(
                    "ALTER TABLE instagram_post_hashes ADD COLUMN IF NOT EXISTS miniatura TEXT NOT NULL DEFAULT ''"
                )
        except Exception:
            pass
        _semear_dominios_iniciais()
        _migrar_estrategia_busca_v2()
        return

    with conexao() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS criadoras (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                nome TEXT NOT NULL UNIQUE,
                email TEXT,
                handle TEXT,
                user_id INTEGER UNIQUE,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS conteudos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES criadoras(id),
                tipo TEXT NOT NULL,
                arquivo TEXT NOT NULL,
                nome_original TEXT,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS hashes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conteudo_id INTEGER NOT NULL REFERENCES conteudos(id),
                posicao INTEGER NOT NULL DEFAULT 0,
                phash TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                password_hash TEXT,
                email_verified INTEGER NOT NULL DEFAULT 0,
                role TEXT NOT NULL DEFAULT 'cliente',
                plano TEXT NOT NULL DEFAULT 'gratis',
                tema TEXT NOT NULL DEFAULT 'claro',
                public_name TEXT,
                public_handle TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS user_search_photos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                arquivo TEXT NOT NULL UNIQUE,
                nome_original TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS perfil_monitorado (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                plataforma TEXT NOT NULL,
                arroba TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'ativo',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (criadora_id, plataforma, arroba)
            );
            CREATE TABLE IF NOT EXISTS nome_variante (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                texto TEXT NOT NULL,
                ativo INTEGER NOT NULL DEFAULT 1,
                origem TEXT NOT NULL DEFAULT 'manual',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (criadora_id, texto)
            );
            CREATE TABLE IF NOT EXISTS pagina_oficial (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                dominio TEXT NOT NULL DEFAULT '',
                origem TEXT NOT NULL DEFAULT 'manual',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (criadora_id, url)
            );
            CREATE INDEX IF NOT EXISTS perfil_monitorado_criadora
            ON perfil_monitorado (criadora_id, status);
            CREATE INDEX IF NOT EXISTS nome_variante_criadora
            ON nome_variante (criadora_id, ativo);
            -- Lista antiga de sites oficiais por conta: substituida por
            -- pagina_oficial, que agora e a unica fonte desse dado.
            DROP TABLE IF EXISTS user_official_sites;
            CREATE TABLE IF NOT EXISTS leak_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                reported_by INTEGER NOT NULL REFERENCES users(id),
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                snippet TEXT NOT NULL DEFAULT '',
                thumbnail TEXT NOT NULL DEFAULT '',
                engine TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                situacao TEXT NOT NULL DEFAULT 'no_ar',
                situacao_em TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                derrubada_status TEXT NOT NULL DEFAULT 'pendente',
                derrubada_canal TEXT NOT NULL DEFAULT '',
                derrubada_atualizado_em TEXT,
                UNIQUE (user_id, url)
            );
            CREATE TABLE IF NOT EXISTS contato_abuso_dominio (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dominio TEXT NOT NULL UNIQUE,
                url_formulario TEXT NOT NULL DEFAULT '',
                email TEXT NOT NULL DEFAULT '',
                observacao TEXT NOT NULL DEFAULT '',
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            -- Fase 5B: quem pode agir sobre o dominio (site, CDN, hospedagem,
            -- registrador). So DNS e RDAP preenchem estas tabelas.
            CREATE TABLE IF NOT EXISTS cadeia_dominio (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dominio TEXT NOT NULL UNIQUE,
                resolvido_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                expira_em TEXT,
                ips TEXT NOT NULL DEFAULT '[]',
                nameservers TEXT NOT NULL DEFAULT '[]',
                cdn TEXT NOT NULL DEFAULT '',
                host_nome TEXT NOT NULL DEFAULT '',
                host_abuse_email TEXT NOT NULL DEFAULT '',
                host_origem TEXT NOT NULL DEFAULT '',
                registrador_nome TEXT NOT NULL DEFAULT '',
                registrador_abuse_email TEXT NOT NULL DEFAULT '',
                rdap_bruto TEXT NOT NULL DEFAULT '{}',
                erro TEXT NOT NULL DEFAULT '',
                host_informado_pela_cdn TEXT NOT NULL DEFAULT '',
                host_informado_em TEXT,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS cadeia_historico (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dominio TEXT NOT NULL,
                resolvido_em TEXT NOT NULL,
                resumo TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS cadeia_historico_dominio
            ON cadeia_historico (dominio, resolvido_em);
            -- Fase 5C: escada de escalonamento. O app nao envia nada; guarda
            -- o texto, o destino e o prazo de cada degrau.
            CREATE TABLE IF NOT EXISTS acao_remocao (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                pedido_id INTEGER NOT NULL REFERENCES pedido_remocao(id) ON DELETE CASCADE,
                dominio TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                camada TEXT NOT NULL,
                degrau TEXT NOT NULL,
                contato_id INTEGER,
                destino TEXT NOT NULL DEFAULT '',
                canal TEXT NOT NULL DEFAULT 'formulario',
                status TEXT NOT NULL DEFAULT 'a_enviar',
                texto TEXT NOT NULL DEFAULT '',
                anotacoes TEXT NOT NULL DEFAULT '',
                prazo_dias INTEGER NOT NULL DEFAULT 4,
                enviado_em TEXT,
                removido_em TEXT,
                proximo_passo_em TEXT,
                checagem_em TEXT,
                checagem_resultado TEXT NOT NULL DEFAULT '',
                sugestao_removido INTEGER NOT NULL DEFAULT 0,
                declaracao_em TEXT,
                declaracao_usuario TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (pedido_id, degrau, url)
            );
            CREATE INDEX IF NOT EXISTS acao_remocao_criadora
            ON acao_remocao (criadora_id, status);
            CREATE INDEX IF NOT EXISTS acao_remocao_pedido
            ON acao_remocao (pedido_id, degrau);
            CREATE TABLE IF NOT EXISTS acao_remocao_evento (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                acao_id INTEGER NOT NULL REFERENCES acao_remocao(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                nota TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS pedido_remocao (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                dominio TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'a_enviar',
                modelo TEXT NOT NULL DEFAULT 'pt',
                texto TEXT NOT NULL DEFAULT '',
                contato_email TEXT NOT NULL DEFAULT '',
                contato_url TEXT NOT NULL DEFAULT '',
                provedor TEXT NOT NULL DEFAULT 'serpapi',
                notas TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                enviado_em TEXT,
                removido_em TEXT,
                checagem_em TEXT,
                checagem_resultado TEXT NOT NULL DEFAULT '',
                checagem_json TEXT NOT NULL DEFAULT '{}',
                proxima_checagem_em TEXT,
                sugestao_removido INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS pedido_remocao_criadora
            ON pedido_remocao (user_id, status);
            CREATE TABLE IF NOT EXISTS pedido_remocao_item (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pedido_id INTEGER NOT NULL REFERENCES pedido_remocao(id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                titulo TEXT NOT NULL DEFAULT '',
                UNIQUE (pedido_id, url)
            );
            CREATE TABLE IF NOT EXISTS pedido_remocao_evento (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pedido_id INTEGER NOT NULL REFERENCES pedido_remocao(id) ON DELETE CASCADE,
                status TEXT NOT NULL,
                nota TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS preferencia_aviso (
                user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                email_scan INTEGER NOT NULL DEFAULT 1,
                resumo_diario INTEGER NOT NULL DEFAULT 0,
                resumo_semanal INTEGER NOT NULL DEFAULT 0,
                email_removido INTEGER NOT NULL DEFAULT 1,
                email_retorno INTEGER NOT NULL DEFAULT 1,
                ultimo_resumo_diario TEXT,
                ultimo_resumo_semanal TEXT,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS aviso_email (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                tipo TEXT NOT NULL,
                chave TEXT NOT NULL UNIQUE,
                assunto TEXT NOT NULL,
                corpo_texto TEXT NOT NULL DEFAULT '',
                corpo_html TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                enviado_em TEXT,
                erro TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS aviso_email_pendente
            ON aviso_email (user_id, enviado_em);
            CREATE TABLE IF NOT EXISTS auditoria_evento (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                actor_label TEXT NOT NULL DEFAULT '',
                acao TEXT NOT NULL,
                alvo_tipo TEXT NOT NULL DEFAULT '',
                alvo_id TEXT NOT NULL DEFAULT '',
                detalhe TEXT NOT NULL DEFAULT '',
                ip TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS auditoria_evento_data
            ON auditoria_evento (criado_em);
            CREATE TABLE IF NOT EXISTS login_tentativa (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL DEFAULT '',
                ip TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS login_tentativa_data
            ON login_tentativa (criado_em);
            CREATE TABLE IF NOT EXISTS plano_limite (
                plano TEXT PRIMARY KEY,
                nome TEXT NOT NULL,
                max_perfis INTEGER NOT NULL DEFAULT 5,
                buscas_dia INTEGER NOT NULL DEFAULT 4,
                frequencia_horas INTEGER NOT NULL DEFAULT 24,
                preco_centavos INTEGER NOT NULL DEFAULT 0,
                descricao TEXT NOT NULL DEFAULT '',
                permite_remocao INTEGER NOT NULL DEFAULT 0,
                limite_remocao INTEGER NOT NULL DEFAULT 0,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS modelo_texto (
                codigo TEXT PRIMARY KEY,
                titulo TEXT NOT NULL DEFAULT '',
                conteudo TEXT NOT NULL,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS image_candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                source_url TEXT NOT NULL,
                title TEXT NOT NULL,
                engine TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                phash TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (user_id, sha256)
            );
            CREATE TABLE IF NOT EXISTS search_candidates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT '',
                snippet TEXT NOT NULL DEFAULT '',
                thumbnail TEXT NOT NULL DEFAULT '',
                engine TEXT NOT NULL,
                phash TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (user_id, url)
            );
            CREATE TABLE IF NOT EXISTS official_image_hashes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                url TEXT NOT NULL,
                phash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (user_id, url)
            );
            CREATE TABLE IF NOT EXISTS instagram_post_hashes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                shortcode TEXT NOT NULL,
                url TEXT NOT NULL,
                miniatura TEXT NOT NULL DEFAULT '',
                phash TEXT NOT NULL,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (user_id, shortcode)
            );
            CREATE TABLE IF NOT EXISTS instagram_busca_controle (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                ultima_busca_em TEXT NOT NULL,
                UNIQUE (user_id)
            );
            CREATE TABLE IF NOT EXISTS auth_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                purpose TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS app_settings (
                name TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS search_snapshots (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (user_id, kind)
            );
            CREATE INDEX IF NOT EXISTS search_snapshots_updated_at
            ON search_snapshots (updated_at);
            CREATE TABLE IF NOT EXISTS busca_execucao (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                provedor TEXT NOT NULL,
                termos_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pendente',
                erro_instagram TEXT,
                erro TEXT,
                resumo_json TEXT NOT NULL DEFAULT '{}',
                criada_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                concluida_em TEXT
            );
            CREATE TABLE IF NOT EXISTS agendamento_busca (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL UNIQUE
                    REFERENCES users(id) ON DELETE CASCADE,
                frequencia TEXT NOT NULL DEFAULT 'semanal',
                hora INTEGER NOT NULL DEFAULT 9,
                dia_semana INTEGER NOT NULL DEFAULT 1,
                ativo INTEGER NOT NULL DEFAULT 1,
                proxima_em TEXT NOT NULL,
                ultima_em TEXT,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT
            );
            CREATE INDEX IF NOT EXISTS agendamento_busca_proxima
            ON agendamento_busca (ativo, proxima_em);
            CREATE TABLE IF NOT EXISTS onboarding_estado (
                criadora_id INTEGER PRIMARY KEY
                    REFERENCES users(id) ON DELETE CASCADE,
                passo_atual INTEGER NOT NULL DEFAULT 1,
                rascunho_json TEXT NOT NULL DEFAULT '{}',
                concluido_em TEXT,
                ultima_atividade TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS onboarding_evento (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                passo INTEGER NOT NULL,
                acao TEXT NOT NULL,
                momento TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS atribuicao (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operador_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (operador_id, criadora_id)
            );
            CREATE TABLE IF NOT EXISTS autorizacao (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                escopo TEXT NOT NULL DEFAULT '[]',
                perfis TEXT NOT NULL DEFAULT '[]',
                modos TEXT NOT NULL DEFAULT '{}',
                inicio TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                fim TEXT,
                status TEXT NOT NULL DEFAULT 'pendente',
                contrato_versao TEXT NOT NULL DEFAULT '',
                contrato_referencia TEXT NOT NULL DEFAULT '',
                contrato_arquivo TEXT NOT NULL DEFAULT '',
                contrato_nome TEXT NOT NULL DEFAULT '',
                contrato_anexado_em TEXT,
                exportado_em TEXT,
                contrato_excluido_em TEXT,
                assinada_em TEXT,
                metodo_assinatura TEXT NOT NULL DEFAULT '',
                revogada_em TEXT,
                motivo TEXT NOT NULL DEFAULT '',
                criado_por INTEGER REFERENCES users(id) ON DELETE SET NULL,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS autorizacao_criadora
            ON autorizacao (criadora_id, status);
            CREATE TABLE IF NOT EXISTS autorizacao_evento (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                autorizacao_id INTEGER NOT NULL REFERENCES autorizacao(id) ON DELETE CASCADE,
                criadora_id INTEGER NOT NULL,
                ator_id INTEGER,
                ator_label TEXT NOT NULL DEFAULT '',
                em_nome_de INTEGER,
                tipo TEXT NOT NULL,
                detalhe TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS autorizacao_evento_autorizacao
            ON autorizacao_evento (autorizacao_id, criado_em);
            CREATE TABLE IF NOT EXISTS pedido_acao (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                criado_por INTEGER REFERENCES users(id) ON DELETE SET NULL,
                origem TEXT NOT NULL DEFAULT 'criadora',
                alvo_tipo TEXT NOT NULL DEFAULT '',
                alvo_id TEXT NOT NULL DEFAULT '',
                descricao TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'aberto',
                resposta TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS pedido_acao_criadora
            ON pedido_acao (criadora_id, status);
            CREATE TABLE IF NOT EXISTS notificacao_operador (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                operador_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                criadora_id INTEGER,
                tipo TEXT NOT NULL,
                mensagem TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                lido_em TEXT
            );
            CREATE INDEX IF NOT EXISTS notificacao_operador_pendente
            ON notificacao_operador (operador_id, lido_em);
            CREATE TABLE IF NOT EXISTS arroba_descoberto (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                criadora_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                plataforma TEXT NOT NULL DEFAULT '',
                arroba TEXT NOT NULL,
                origem TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (criadora_id, plataforma, arroba)
            );
            """
        )
        try:
            conn.execute(
                "ALTER TABLE instagram_post_hashes ADD COLUMN miniatura TEXT NOT NULL DEFAULT ''"
            )
        except Exception:
            pass
        _criar_tabelas_dominios(conn)
        _criar_tabelas_reupload(conn)
        _criar_tabelas_telegram(conn)
        _criar_tabelas_limite_taxa(conn)
    _migrar_paginas_oficiais_legadas()
    _migrar_usuarios()
    _migrar_identidade_externa()
    _migrar_criadoras()
    _migrar_busca_provedores()
    _migrar_busca_execucao()
    _migrar_leak_reports()
    _migrar_candidatos_revisao()
    _migrar_plano_usuario()
    _migrar_reupload()
    _migrar_tipo_fonte()
    _migrar_dominios_admin()
    _migrar_atividade()
    _migrar_coleta()
    _migrar_consentimento()
    _migrar_referencias()
    _migrar_candidatos_imagem()
    _migrar_validacao_imagem()
    _migrar_rosto()
    _migrar_perfil_resolucao()
    _migrar_descoberta_contas()
    _migrar_estrategia_busca()

    _criar_tabelas_fase_r()
    _migrar_fase_r()
    _migrar_avisos_resultado()
    _migrar_derrubadas()
    _semear_planos()
    _semear_dominios_iniciais()
    purgar_auditoria()
    _migrar_estrategia_busca_v2()


def _iniciar_banco_postgresql():
    comandos = (
        """
        CREATE TABLE IF NOT EXISTS criadoras (
            id BIGSERIAL PRIMARY KEY,
            nome TEXT NOT NULL UNIQUE,
            email TEXT,
            handle TEXT,
            user_id BIGINT UNIQUE,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS conteudos (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL REFERENCES criadoras(id),
            tipo TEXT NOT NULL,
            arquivo TEXT NOT NULL,
            nome_original TEXT,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS hashes (
            id BIGSERIAL PRIMARY KEY,
            conteudo_id BIGINT NOT NULL REFERENCES conteudos(id),
            posicao INTEGER NOT NULL DEFAULT 0,
            phash TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS users (
            id BIGSERIAL PRIMARY KEY,
            username TEXT NOT NULL,
            email TEXT NOT NULL,
            password_hash TEXT,
            email_verified INTEGER NOT NULL DEFAULT 0,
            role TEXT NOT NULL DEFAULT 'cliente',
            plano TEXT NOT NULL DEFAULT 'gratis',
            tema TEXT NOT NULL DEFAULT 'claro',
            public_name TEXT,
            public_handle TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS user_search_photos (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            arquivo TEXT NOT NULL UNIQUE,
            nome_original TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS perfil_monitorado (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            plataforma TEXT NOT NULL,
            arroba TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ativo',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (criadora_id, plataforma, arroba)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS nome_variante (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            texto TEXT NOT NULL,
            ativo INTEGER NOT NULL DEFAULT 1,
            origem TEXT NOT NULL DEFAULT 'manual',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (criadora_id, texto)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS pagina_oficial (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            dominio TEXT NOT NULL DEFAULT '',
            origem TEXT NOT NULL DEFAULT 'manual',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (criadora_id, url)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS perfil_monitorado_criadora
        ON perfil_monitorado (criadora_id, status)
        """,
        """
        CREATE INDEX IF NOT EXISTS nome_variante_criadora
        ON nome_variante (criadora_id, ativo)
        """,
        """
        DROP TABLE IF EXISTS user_official_sites
        """,
        """
        CREATE TABLE IF NOT EXISTS leak_reports (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            reported_by BIGINT NOT NULL REFERENCES users(id),
            url TEXT NOT NULL,
            title TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            snippet TEXT NOT NULL DEFAULT '',
            thumbnail TEXT NOT NULL DEFAULT '',
            engine TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            situacao TEXT NOT NULL DEFAULT 'no_ar',
            situacao_em TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            derrubada_status TEXT NOT NULL DEFAULT 'pendente',
            derrubada_canal TEXT NOT NULL DEFAULT '',
            derrubada_atualizado_em TEXT,
            UNIQUE (user_id, url)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS contato_abuso_dominio (
            id BIGSERIAL PRIMARY KEY,
            dominio TEXT NOT NULL UNIQUE,
            url_formulario TEXT NOT NULL DEFAULT '',
            email TEXT NOT NULL DEFAULT '',
            observacao TEXT NOT NULL DEFAULT '',
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cadeia_dominio (
            id BIGSERIAL PRIMARY KEY,
            dominio TEXT NOT NULL UNIQUE,
            resolvido_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            expira_em TEXT,
            ips JSONB NOT NULL DEFAULT '[]'::jsonb,
            nameservers JSONB NOT NULL DEFAULT '[]'::jsonb,
            cdn TEXT NOT NULL DEFAULT '',
            host_nome TEXT NOT NULL DEFAULT '',
            host_abuse_email TEXT NOT NULL DEFAULT '',
            host_origem TEXT NOT NULL DEFAULT '',
            registrador_nome TEXT NOT NULL DEFAULT '',
            registrador_abuse_email TEXT NOT NULL DEFAULT '',
            rdap_bruto JSONB NOT NULL DEFAULT '{}'::jsonb,
            erro TEXT NOT NULL DEFAULT '',
            host_informado_pela_cdn TEXT NOT NULL DEFAULT '',
            host_informado_em TEXT,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS cadeia_historico (
            id BIGSERIAL PRIMARY KEY,
            dominio TEXT NOT NULL,
            resolvido_em TEXT NOT NULL,
            resumo JSONB NOT NULL DEFAULT '{}'::jsonb
        )
        """,
        "CREATE INDEX IF NOT EXISTS cadeia_historico_dominio ON cadeia_historico (dominio, resolvido_em)",
        """
        CREATE TABLE IF NOT EXISTS pedido_remocao (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            dominio TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'a_enviar',
            modelo TEXT NOT NULL DEFAULT 'pt',
            texto TEXT NOT NULL DEFAULT '',
            contato_email TEXT NOT NULL DEFAULT '',
            contato_url TEXT NOT NULL DEFAULT '',
            provedor TEXT NOT NULL DEFAULT 'serpapi',
            notas TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            enviado_em TEXT,
            removido_em TEXT,
            checagem_em TEXT,
            checagem_resultado TEXT NOT NULL DEFAULT '',
            checagem_json TEXT NOT NULL DEFAULT '{}',
            proxima_checagem_em TEXT,
            sugestao_removido INTEGER NOT NULL DEFAULT 0
        )
        """,
        "CREATE INDEX IF NOT EXISTS pedido_remocao_criadora ON pedido_remocao (user_id, status)",
        """
        CREATE TABLE IF NOT EXISTS pedido_remocao_item (
            id BIGSERIAL PRIMARY KEY,
            pedido_id BIGINT NOT NULL REFERENCES pedido_remocao(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            titulo TEXT NOT NULL DEFAULT '',
            UNIQUE (pedido_id, url)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS pedido_remocao_evento (
            id BIGSERIAL PRIMARY KEY,
            pedido_id BIGINT NOT NULL REFERENCES pedido_remocao(id) ON DELETE CASCADE,
            status TEXT NOT NULL,
            nota TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS acao_remocao (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            pedido_id BIGINT NOT NULL REFERENCES pedido_remocao(id) ON DELETE CASCADE,
            dominio TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL DEFAULT '',
            camada TEXT NOT NULL,
            degrau TEXT NOT NULL,
            contato_id BIGINT,
            destino TEXT NOT NULL DEFAULT '',
            canal TEXT NOT NULL DEFAULT 'formulario',
            status TEXT NOT NULL DEFAULT 'a_enviar',
            texto TEXT NOT NULL DEFAULT '',
            anotacoes TEXT NOT NULL DEFAULT '',
            prazo_dias INTEGER NOT NULL DEFAULT 4,
            enviado_em TEXT,
            removido_em TEXT,
            proximo_passo_em TEXT,
            checagem_em TEXT,
            checagem_resultado TEXT NOT NULL DEFAULT '',
            sugestao_removido INTEGER NOT NULL DEFAULT 0,
            declaracao_em TEXT,
            declaracao_usuario TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (pedido_id, degrau, url)
        )
        """,
        "CREATE INDEX IF NOT EXISTS acao_remocao_criadora ON acao_remocao (criadora_id, status)",
        "CREATE INDEX IF NOT EXISTS acao_remocao_pedido ON acao_remocao (pedido_id, degrau)",
        """
        CREATE TABLE IF NOT EXISTS acao_remocao_evento (
            id BIGSERIAL PRIMARY KEY,
            acao_id BIGINT NOT NULL REFERENCES acao_remocao(id) ON DELETE CASCADE,
            status TEXT NOT NULL,
            nota TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS preferencia_aviso (
            user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            email_scan INTEGER NOT NULL DEFAULT 1,
            resumo_diario INTEGER NOT NULL DEFAULT 0,
            resumo_semanal INTEGER NOT NULL DEFAULT 0,
            email_removido INTEGER NOT NULL DEFAULT 1,
            email_retorno INTEGER NOT NULL DEFAULT 1,
            ultimo_resumo_diario TEXT,
            ultimo_resumo_semanal TEXT,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS aviso_email (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            tipo TEXT NOT NULL,
            chave TEXT NOT NULL UNIQUE,
            assunto TEXT NOT NULL,
            corpo_texto TEXT NOT NULL DEFAULT '',
            corpo_html TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            enviado_em TEXT,
            erro TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX IF NOT EXISTS aviso_email_pendente ON aviso_email (user_id, enviado_em)",
        """
        CREATE TABLE IF NOT EXISTS auditoria_evento (
            id BIGSERIAL PRIMARY KEY,
            actor_user_id BIGINT REFERENCES users(id) ON DELETE SET NULL,
            actor_label TEXT NOT NULL DEFAULT '',
            acao TEXT NOT NULL,
            alvo_tipo TEXT NOT NULL DEFAULT '',
            alvo_id TEXT NOT NULL DEFAULT '',
            detalhe TEXT NOT NULL DEFAULT '',
            ip TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS auditoria_evento_data ON auditoria_evento (criado_em)",
        """
        CREATE TABLE IF NOT EXISTS login_tentativa (
            id BIGSERIAL PRIMARY KEY,
            username TEXT NOT NULL DEFAULT '',
            ip TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS login_tentativa_data ON login_tentativa (criado_em)",
        """
        CREATE TABLE IF NOT EXISTS plano_limite (
            plano TEXT PRIMARY KEY,
            nome TEXT NOT NULL,
            max_perfis INTEGER NOT NULL DEFAULT 5,
            buscas_dia INTEGER NOT NULL DEFAULT 4,
            frequencia_horas INTEGER NOT NULL DEFAULT 24,
            preco_centavos INTEGER NOT NULL DEFAULT 0,
            descricao TEXT NOT NULL DEFAULT '',
            permite_remocao INTEGER NOT NULL DEFAULT 0,
            limite_remocao INTEGER NOT NULL DEFAULT 0,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS modelo_texto (
            codigo TEXT PRIMARY KEY,
            titulo TEXT NOT NULL DEFAULT '',
            conteudo TEXT NOT NULL,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS image_candidates (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            source_url TEXT NOT NULL,
            title TEXT NOT NULL,
            engine TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            phash TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, sha256)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS search_candidates (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            title TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            snippet TEXT NOT NULL DEFAULT '',
            thumbnail TEXT NOT NULL DEFAULT '',
            engine TEXT NOT NULL,
            phash TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, url)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS official_image_hashes (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            url TEXT NOT NULL,
            phash TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, url)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS instagram_post_hashes (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            shortcode TEXT NOT NULL,
            url TEXT NOT NULL,
            miniatura TEXT NOT NULL DEFAULT '',
            phash TEXT NOT NULL,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, shortcode)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS instagram_busca_controle (
            id BIGSERIAL PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            ultima_busca_em TEXT NOT NULL,
            UNIQUE (user_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS auth_tokens (
            token_hash TEXT PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            purpose TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS auth_sessions (
            token_hash TEXT PRIMARY KEY,
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            name TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS search_snapshots (
            user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (user_id, kind)
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS search_snapshots_updated_at
        ON search_snapshots (updated_at)
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower
        ON users (lower(username))
        """,
        """
        CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower
        ON users (lower(email))
        """,
        """
        CREATE TABLE IF NOT EXISTS busca_execucao (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            provedor TEXT NOT NULL,
            termos_json JSONB NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'pendente',
            erro_instagram TEXT,
            erro TEXT,
            resumo_json JSONB NOT NULL DEFAULT '{}',
            criada_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            concluida_em TEXT
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS busca_execucao_criadora
        ON busca_execucao (criadora_id, criada_em DESC)
        """,
        """
        CREATE TABLE IF NOT EXISTS agendamento_busca (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL UNIQUE
                REFERENCES users(id) ON DELETE CASCADE,
            frequencia TEXT NOT NULL DEFAULT 'semanal',
            hora INTEGER NOT NULL DEFAULT 9,
            dia_semana INTEGER NOT NULL DEFAULT 1,
            ativo INTEGER NOT NULL DEFAULT 1,
            proxima_em TEXT NOT NULL,
            ultima_em TEXT,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS agendamento_busca_proxima
        ON agendamento_busca (ativo, proxima_em)
        """,
        """
        CREATE TABLE IF NOT EXISTS onboarding_estado (
            criadora_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
            passo_atual INTEGER NOT NULL DEFAULT 1,
            rascunho_json JSONB NOT NULL DEFAULT '{}',
            concluido_em TEXT,
            ultima_atividade TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS onboarding_evento (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            passo INTEGER NOT NULL,
            acao TEXT NOT NULL,
            momento TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS arroba_descoberto (
            id BIGSERIAL PRIMARY KEY,
            criadora_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            plataforma TEXT NOT NULL DEFAULT '',
            arroba TEXT NOT NULL,
            origem TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (criadora_id, plataforma, arroba)
        )
        """,
    )
    with conexao() as conn:
        for comando in comandos:
            conn.execute(comando)
        _criar_tabelas_dominios(conn)
        _criar_tabelas_reupload(conn)
        _criar_tabelas_telegram(conn)
        _criar_tabelas_limite_taxa(conn)


COLUNAS_BUSCA_PROVEDORES = {
    "execucao_id": "BIGINT",
    "url_normalizada": "TEXT NOT NULL DEFAULT ''",
    "dominio": "TEXT NOT NULL DEFAULT ''",
    "nota": "INTEGER NOT NULL DEFAULT 0",
    "motivos_json": "JSONB NOT NULL DEFAULT '[]'",
    "classificacao": "TEXT NOT NULL DEFAULT 'indefinido'",
    "primeira_vez_em": "TEXT",
    "ultima_vez_em": "TEXT",
    "resposta_bruta_json": "JSONB NOT NULL DEFAULT '{}'",
    "novo_para_criadora": "BOOLEAN NOT NULL DEFAULT TRUE",
    "chave_grupo": "TEXT NOT NULL DEFAULT ''",
    "consulta_log_id": "BIGINT",
    "posicao_busca": "INTEGER",
    "nota_criadora": "TEXT NOT NULL DEFAULT ''",
}
_COLUNAS_BUSCA_PROVEDORES_SQLITE = {
    "execucao_id": "INTEGER",
    "url_normalizada": "TEXT NOT NULL DEFAULT ''",
    "dominio": "TEXT NOT NULL DEFAULT ''",
    "nota": "INTEGER NOT NULL DEFAULT 0",
    "motivos_json": "TEXT NOT NULL DEFAULT '[]'",
    "classificacao": "TEXT NOT NULL DEFAULT 'indefinido'",
    "primeira_vez_em": "TEXT",
    "ultima_vez_em": "TEXT",
    "resposta_bruta_json": "TEXT NOT NULL DEFAULT '{}'",
    "novo_para_criadora": "INTEGER NOT NULL DEFAULT 1",
    "chave_grupo": "TEXT NOT NULL DEFAULT ''",
    "consulta_log_id": "INTEGER",
    "posicao_busca": "INTEGER",
    "nota_criadora": "TEXT NOT NULL DEFAULT ''",
}


def _migrar_busca_provedores():
    """Adiciona as colunas de pontuacao/classificacao em search_candidates.

    A tabela existente e reaproveitada: status, url unica por criadora e a tela
    de revisao continuam valendo. Nenhum dado salvo e apagado.
    """
    with conexao() as conn:
        if usando_postgresql():
            for coluna, tipo in COLUNAS_BUSCA_PROVEDORES.items():
                conn.execute(
                    f"ALTER TABLE search_candidates ADD COLUMN IF NOT EXISTS {coluna} {tipo}"
                )
        else:
            existentes = {
                coluna["name"]
                for coluna in conn.execute("PRAGMA table_info(search_candidates)")
            }
            for coluna, tipo in _COLUNAS_BUSCA_PROVEDORES_SQLITE.items():
                if coluna not in existentes:
                    conn.execute(
                        f"ALTER TABLE search_candidates ADD COLUMN {coluna} {tipo}"
                    )
        conn.execute(
            "UPDATE search_candidates SET url_normalizada = url"
            " WHERE url_normalizada IS NULL OR url_normalizada = ''"
        )
        conn.execute(
            "UPDATE search_candidates SET primeira_vez_em = created_at"
            " WHERE primeira_vez_em IS NULL"
        )
        conn.execute(
            "UPDATE search_candidates SET ultima_vez_em = created_at"
            " WHERE ultima_vez_em IS NULL"
        )
        _criar_tabela_consulta_log(conn)


COLUNAS_BUSCA_EXECUCAO = {
    "origem": "TEXT NOT NULL DEFAULT 'manual'",
    "agendamento_id": "BIGINT",
    "iniciada_em": "TEXT",
    "duracao_ms": "INTEGER",
    "motivo_falha": "TEXT NOT NULL DEFAULT ''",
}
_COLUNAS_BUSCA_EXECUCAO_SQLITE = {
    "origem": "TEXT NOT NULL DEFAULT 'manual'",
    "agendamento_id": "INTEGER",
    "iniciada_em": "TEXT",
    "duracao_ms": "INTEGER",
    "motivo_falha": "TEXT NOT NULL DEFAULT ''",
}


def _migrar_leak_reports():
    """Situacao do pedido de remocao, sem apagar nenhum relato existente."""
    with conexao() as conn:
        if usando_postgresql():
            for coluna, tipo in (
                ("situacao", "TEXT NOT NULL DEFAULT 'no_ar'"),
                ("situacao_em", "TEXT"),
            ):
                conn.execute(
                    f"ALTER TABLE leak_reports ADD COLUMN IF NOT EXISTS {coluna} {tipo}"
                )
        else:
            existentes = {
                coluna["name"]
                for coluna in conn.execute("PRAGMA table_info(leak_reports)")
            }
            for coluna, tipo in (
                ("situacao", "TEXT NOT NULL DEFAULT 'no_ar'"),
                ("situacao_em", "TEXT"),
            ):
                if coluna not in existentes:
                    conn.execute(
                        f"ALTER TABLE leak_reports ADD COLUMN {coluna} {tipo}"
                    )


def _migrar_candidatos_revisao():
    """Data da revisao do candidato, para a linha do tempo."""
    with conexao() as conn:
        if usando_postgresql():
            conn.execute(
                "ALTER TABLE search_candidates ADD COLUMN IF NOT EXISTS reviewed_at TEXT"
            )
        else:
            existentes = {
                coluna["name"]
                for coluna in conn.execute("PRAGMA table_info(search_candidates)")
            }
            if "reviewed_at" not in existentes:
                conn.execute("ALTER TABLE search_candidates ADD COLUMN reviewed_at TEXT")


def _migrar_busca_execucao():
    """Colunas do agendamento na tabela de execucoes, sem apagar historico.

    As execucoes antigas ficam com origem 'manual' e sem duracao; nada e
    reescrito, so o que faltava passa a existir.
    """
    with conexao() as conn:
        if usando_postgresql():
            for coluna, tipo in COLUNAS_BUSCA_EXECUCAO.items():
                conn.execute(
                    f"ALTER TABLE busca_execucao ADD COLUMN IF NOT EXISTS {coluna} {tipo}"
                )
        else:
            existentes = {
                coluna["name"]
                for coluna in conn.execute("PRAGMA table_info(busca_execucao)")
            }
            for coluna, tipo in _COLUNAS_BUSCA_EXECUCAO_SQLITE.items():
                if coluna not in existentes:
                    conn.execute(
                        f"ALTER TABLE busca_execucao ADD COLUMN {coluna} {tipo}"
                    )


def _criar_tabela_consulta_log(conn):
    """Log de cada consulta executada: modelo, texto, parametros e posicoes."""
    id_execucao = "BIGSERIAL" if usando_postgresql() else "INTEGER"
    json_padrao = "'{}'" if usando_postgresql() else "'{}'"
    json_lista = "'[]'"
    if usando_postgresql():
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS consulta_log (
                id BIGSERIAL PRIMARY KEY,
                execucao_id BIGINT REFERENCES busca_execucao(id) ON DELETE CASCADE,
                modelo TEXT NOT NULL DEFAULT '',
                consulta_exata TEXT NOT NULL,
                parametros_json JSONB NOT NULL DEFAULT {json_padrao},
                posicao_do_candidato INTEGER,
                posicoes_json JSONB NOT NULL DEFAULT {json_lista},
                resposta_bruta_json JSONB NOT NULL DEFAULT {json_padrao},
                criada_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS consulta_log_execucao"
            " ON consulta_log (execucao_id, id)"
        )
        return
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS consulta_log (
            id {id_execucao} PRIMARY KEY AUTOINCREMENT,
            execucao_id INTEGER REFERENCES busca_execucao(id) ON DELETE CASCADE,
            modelo TEXT NOT NULL DEFAULT '',
            consulta_exata TEXT NOT NULL,
            parametros_json TEXT NOT NULL DEFAULT {json_padrao},
            posicao_do_candidato INTEGER,
            posicoes_json TEXT NOT NULL DEFAULT {json_lista},
            resposta_bruta_json TEXT NOT NULL DEFAULT {json_padrao},
            criada_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS consulta_log_execucao"
        " ON consulta_log (execucao_id, id)"
    )


TIPOS_DOMINIO = (
    "hospedagem_arquivos",
    "indice_albuns",
    "agregador_vazamento",
    "forum",
    "outro",
)
STATUS_DOMINIO = ("observado", "sugerido", "aprovado", "rejeitado")


def _colunas_de_tabela(conn, tabela: str) -> set[str]:
    if usando_postgresql():
        linhas = conn.execute(
            "SELECT column_name FROM information_schema.columns"
            " WHERE table_name = ?",
            (tabela,),
        ).fetchall()
        return {linha["column_name"] for linha in linhas}
    return {linha["name"] for linha in conn.execute(f"PRAGMA table_info({tabela})")}


def _adicionar_colunas(conn, tabela: str, colunas: dict) -> None:
    existentes = _colunas_de_tabela(conn, tabela)
    for coluna, definicao in colunas.items():
        if coluna in existentes:
            continue
        if usando_postgresql():
            conn.execute(
                f"ALTER TABLE {tabela} ADD COLUMN IF NOT EXISTS {coluna} {definicao}"
            )
        else:
            conn.execute(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {definicao}")


def _migrar_tipo_fonte():
    """Tipo da fonte no candidato e fila de perfis falsos (card #33)."""
    pg = usando_postgresql()
    id_tipo = "BIGINT" if pg else "INTEGER"
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with conexao() as conn:
        _adicionar_colunas(
            conn,
            "search_candidates",
            {
                "tipo_fonte": "TEXT NOT NULL DEFAULT ''",
                "plataforma": "TEXT NOT NULL DEFAULT ''",
                "perfil_arroba": "TEXT NOT NULL DEFAULT ''",
                "tipo_pagina": "TEXT NOT NULL DEFAULT ''",
                "relacao_perfil": "TEXT NOT NULL DEFAULT ''",
            },
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS perfil_falso (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                candidato_id {id_tipo} NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                plataforma TEXT NOT NULL DEFAULT '',
                arroba TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'novo',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (criadora_id, candidato_id)
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS perfil_falso_status"
            " ON perfil_falso (criadora_id, status)"
        )


def _migrar_dominios_admin():
    """Foco, uso misto, atividade e relacionados em dominio_suspeito (K1)."""
    with conexao() as conn:
        _adicionar_colunas(
            conn,
            "dominio_suspeito",
            {
                "foco": "INTEGER NOT NULL DEFAULT 0",
                "prioridade": "INTEGER NOT NULL DEFAULT 0",
                "uso_misto": "INTEGER NOT NULL DEFAULT 0",
                "dominios_relacionados": "TEXT NOT NULL DEFAULT ''",
                "ativo": "TEXT NOT NULL DEFAULT 'desconhecido'",
                "redireciona_para": "TEXT NOT NULL DEFAULT ''",
                "verificado_em": "TEXT NOT NULL DEFAULT ''",
            },
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS dominio_suspeito_foco"
            " ON dominio_suspeito (foco, prioridade)"
        )


def _migrar_atividade():
    """Links persistentes e sinais de atividade de forum (card K3)."""
    pg = usando_postgresql()
    id_tipo = "BIGINT" if pg else "INTEGER"
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    tipo_json = "JSONB" if pg else "TEXT"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS link_persistente (
                candidato_id {id_tipo} PRIMARY KEY,
                criadora_id {id_tipo} NOT NULL,
                url TEXT NOT NULL DEFAULT '',
                dominio TEXT NOT NULL DEFAULT '',
                titulo TEXT NOT NULL DEFAULT '',
                motivo TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ativo',
                nivel TEXT NOT NULL DEFAULT 'sem_dados',
                proxima_leitura TEXT,
                ultima_leitura TEXT,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS link_persistente_leitura"
            " ON link_persistente (status, proxima_leitura)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS sinal_atividade (
                id {pk},
                candidato_id {id_tipo} NOT NULL,
                coletado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                respostas INTEGER,
                visualizacoes INTEGER,
                curtidas INTEGER,
                ultima_atividade TEXT NOT NULL DEFAULT '',
                posts_novos INTEGER,
                posts_com_pedido INTEGER,
                ids_posts_vistos TEXT NOT NULL DEFAULT '',
                fonte TEXT NOT NULL DEFAULT 'busca',
                estado TEXT NOT NULL DEFAULT 'sem_dados',
                motivos {tipo_json} NOT NULL DEFAULT '[]'
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS sinal_atividade_candidato"
            " ON sinal_atividade (candidato_id, id)"
        )





def _migrar_coleta():
    """Auditoria das leituras do coletor (card K0), sem conteúdo de página."""
    pg = usando_postgresql()
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS coleta_log (
                id {pk},
                url TEXT NOT NULL DEFAULT '',
                dominio TEXT NOT NULL DEFAULT '',
                backend TEXT NOT NULL DEFAULT '',
                status_http INTEGER,
                bytes INTEGER NOT NULL DEFAULT 0,
                duracao_ms INTEGER NOT NULL DEFAULT 0,
                motivo_bloqueio TEXT NOT NULL DEFAULT '',
                motivo_codigo TEXT NOT NULL DEFAULT '',
                estado TEXT NOT NULL DEFAULT '',
                gatilho TEXT NOT NULL DEFAULT '',
                hash_conteudo TEXT NOT NULL DEFAULT '',
                executado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS coleta_log_dominio"
            " ON coleta_log (dominio, id)"
        )


def _migrar_consentimento():
    """Consentimentos de imagem e biometria (card V0), só com números."""
    pg = usando_postgresql()
    id_tipo = "BIGINT" if pg else "INTEGER"
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS consentimento_imagem (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                tipo TEXT NOT NULL DEFAULT 'imagem',
                versao_texto TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'ativo',
                titularidade INTEGER NOT NULL DEFAULT 0,
                metodo TEXT NOT NULL DEFAULT '',
                referencia TEXT NOT NULL DEFAULT '',
                registrado_por {id_tipo},
                em_nome_de {id_tipo},
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                suspenso_em TEXT,
                revogado_em TEXT,
                apagar_em TEXT,
                apagado_em TEXT,
                apagado_quantidade INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS consentimento_criadora"
            " ON consentimento_imagem (criadora_id, tipo, id)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS consentimento_evento (
                id {pk},
                consentimento_id {id_tipo} NOT NULL DEFAULT 0,
                criadora_id {id_tipo} NOT NULL,
                tipo TEXT NOT NULL DEFAULT '',
                evento TEXT NOT NULL DEFAULT '',
                detalhe TEXT NOT NULL DEFAULT '',
                ator_user_id {id_tipo},
                em_nome_de {id_tipo},
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS consentimento_evento_criadora"
            " ON consentimento_evento (criadora_id, id)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS dado_derivado_imagem (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                tipo TEXT NOT NULL DEFAULT 'imagem',
                referencia TEXT NOT NULL DEFAULT '',
                valor TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS dado_derivado_criadora"
            " ON dado_derivado_imagem (criadora_id, tipo)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS consentimento_apagamento (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                tipo TEXT NOT NULL DEFAULT '',
                quantidade INTEGER NOT NULL DEFAULT 0,
                detalhe TEXT NOT NULL DEFAULT '',
                ator_user_id {id_tipo},
                em_nome_de {id_tipo},
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS job_imagem (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                tipo TEXT NOT NULL DEFAULT 'imagem',
                referencia TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pendente',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS job_imagem_criadora"
            " ON job_imagem (criadora_id, tipo, status)"
        )


def _migrar_referencias():
    """Base de referência da criadora (card V1): hashes e, só para foto
    pública, uma prévia pequena; upload nunca guarda pixel."""
    pg = usando_postgresql()
    id_tipo = "BIGINT" if pg else "INTEGER"
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    tipo_json = "JSONB" if pg else "TEXT"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS referencia_imagem (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                origem TEXT NOT NULL DEFAULT 'upload_criadora',
                tipo TEXT NOT NULL DEFAULT 'foto',
                midia_origem TEXT NOT NULL DEFAULT '',
                hashes {tipo_json} NOT NULL DEFAULT '{{}}',
                impressao TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                ativo INTEGER NOT NULL DEFAULT 1,
                consentimento_id {id_tipo}
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS referencia_imagem_criadora"
            " ON referencia_imagem (criadora_id, tipo, ativo)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS referencia_imagem_dedup"
            " ON referencia_imagem (criadora_id, tipo, midia_origem, impressao)"
        )
        # Prévia em data URI, só para a foto pública do perfil (ver D136).
        _adicionar_colunas(
            conn, "referencia_imagem", {"miniatura": "TEXT NOT NULL DEFAULT ''"}
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS referencia_job (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                tipo TEXT NOT NULL DEFAULT 'video',
                origem TEXT NOT NULL DEFAULT 'upload_criadora',
                token TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pendente',
                total INTEGER NOT NULL DEFAULT 0,
                mensagem TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                iniciado_em TEXT,
                concluido_em TEXT
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS referencia_job_criadora"
            " ON referencia_job (criadora_id, status, id)"
        )


def _migrar_candidatos_imagem():
    """Imagens dos candidatos (card V2): hashes e prévia legível, sem o original."""
    pg = usando_postgresql()
    id_tipo = "BIGINT" if pg else "INTEGER"
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    tipo_json = "JSONB" if pg else "TEXT"
    tipo_blob = "BYTEA" if pg else "BLOB"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS candidato_imagem (
                id {pk},
                candidato_id {id_tipo} NOT NULL,
                criadora_id {id_tipo} NOT NULL,
                origem TEXT NOT NULL DEFAULT '',
                hashes {tipo_json} NOT NULL DEFAULT '{{}}',
                largura INTEGER NOT NULL DEFAULT 0,
                altura INTEGER NOT NULL DEFAULT 0,
                estado TEXT NOT NULL DEFAULT 'ok',
                motivo TEXT NOT NULL DEFAULT '',
                miniatura_borrada {tipo_blob},
                provedor TEXT NOT NULL DEFAULT '',
                duracao_ms INTEGER NOT NULL DEFAULT 0,
                coletado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS candidato_imagem_dedup"
            " ON candidato_imagem (candidato_id, origem)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS candidato_imagem_criadora"
            " ON candidato_imagem (criadora_id, estado)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS candidato_imagem_job (
                id {pk},
                candidato_id {id_tipo} NOT NULL,
                criadora_id {id_tipo} NOT NULL,
                provedor TEXT NOT NULL DEFAULT '',
                prioridade INTEGER NOT NULL DEFAULT 50,
                estado TEXT NOT NULL DEFAULT 'pendente',
                tentativas INTEGER NOT NULL DEFAULT 0,
                mensagem TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                iniciado_em TEXT,
                concluido_em TEXT
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS candidato_imagem_job_dedup"
            " ON candidato_imagem_job (candidato_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS candidato_imagem_job_fila"
            " ON candidato_imagem_job (estado, prioridade, id)"
        )


def _migrar_validacao_imagem():
    """Avaliação por imagem e faixas (card V3) e revisão com imagem (V5).

    Só números, hashes e decisões. Nenhuma imagem entra nestas tabelas.
    """
    pg = usando_postgresql()
    id_tipo = "BIGINT" if pg else "INTEGER"
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    tipo_json = "JSONB" if pg else "TEXT"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS avaliacao_candidato (
                id {pk},
                candidato_id {id_tipo} NOT NULL UNIQUE,
                criadora_id {id_tipo} NOT NULL,
                nota_texto INTEGER NOT NULL DEFAULT 0,
                nota_imagem INTEGER,
                nota_rosto INTEGER,
                n_rostos INTEGER NOT NULL DEFAULT 0,
                nota_final INTEGER NOT NULL DEFAULT 0,
                faixa TEXT NOT NULL DEFAULT 'sem_imagem',
                concordancia INTEGER NOT NULL DEFAULT 0,
                referencia_id {id_tipo},
                hash_tipo TEXT NOT NULL DEFAULT '',
                motivos_json {tipo_json} NOT NULL DEFAULT '[]',
                explicacao TEXT NOT NULL DEFAULT '',
                modo_sombra INTEGER NOT NULL DEFAULT 1,
                amostra_auditoria INTEGER NOT NULL DEFAULT 0,
                decisao_maquina TEXT NOT NULL DEFAULT '',
                decisao_humana TEXT NOT NULL DEFAULT '',
                decidido_por {id_tipo},
                decidido_em TEXT,
                avaliado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS avaliacao_candidato_faixa"
            " ON avaliacao_candidato (criadora_id, faixa)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS avaliacao_candidato_amostra"
            " ON avaliacao_candidato (criadora_id, amostra_auditoria)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS rejeicao_hash (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                tipo_hash TEXT NOT NULL DEFAULT '',
                valor TEXT NOT NULL DEFAULT '',
                origem TEXT NOT NULL DEFAULT '',
                candidato_id {id_tipo},
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS rejeicao_hash_dedup"
            " ON rejeicao_hash (criadora_id, tipo_hash, valor)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS hash_vazado_confirmado (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                tipo_hash TEXT NOT NULL DEFAULT '',
                valor TEXT NOT NULL DEFAULT '',
                candidato_id {id_tipo},
                origem TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS hash_vazado_confirmado_dedup"
            " ON hash_vazado_confirmado (criadora_id, tipo_hash, valor)"
        )


def _migrar_rosto():
    """Reconhecimento facial (card V4): só embeddings criptografados da criadora.

    O embedding de candidato nunca é gravado; só a nota, o número de rostos e a
    data, que ficam em `avaliacao_candidato`.
    """
    pg = usando_postgresql()
    id_tipo = "BIGINT" if pg else "INTEGER"
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    tipo_blob = "BYTEA" if pg else "BLOB"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS referencia_rosto (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                embedding {tipo_blob} NOT NULL,
                dimensao INTEGER NOT NULL DEFAULT 0,
                qualidade INTEGER NOT NULL DEFAULT 0,
                pose TEXT NOT NULL DEFAULT 'nao_informada',
                origem TEXT NOT NULL DEFAULT '',
                consentimento_id {id_tipo},
                ativo INTEGER NOT NULL DEFAULT 1,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS referencia_rosto_criadora"
            " ON referencia_rosto (criadora_id, ativo)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS rosto_job (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                candidato_id {id_tipo} NOT NULL,
                estado TEXT NOT NULL DEFAULT 'pendente',
                mensagem TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS rosto_job_dedup"
            " ON rosto_job (candidato_id)"
        )


def _criar_tabelas_dominios(conn):
    """Dominios suspeitos, ignorados e aparicoes por execucao.

    O registro por execucao (`dominio_execucao`) e o que permite contar
    execucoes/criadoras distintas sem expor quais criadoras viram o dominio.
    """
    tipo_json = "JSONB" if usando_postgresql() else "TEXT"
    id_execucao = "BIGINT" if usando_postgresql() else "INTEGER"
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS dominio_suspeito (
            dominio TEXT PRIMARY KEY,
            tipo TEXT NOT NULL DEFAULT 'outro',
            status TEXT NOT NULL DEFAULT 'sugerido',
            origem TEXT NOT NULL DEFAULT 'auto',
            n_aparicoes INTEGER NOT NULL DEFAULT 0,
            n_execucoes_distintas INTEGER NOT NULL DEFAULT 0,
            n_criadoras_distintas INTEGER NOT NULL DEFAULT 0,
            n_confirmados INTEGER NOT NULL DEFAULT 0,
            n_falsos INTEGER NOT NULL DEFAULT 0,
            motivos {tipo_json} NOT NULL DEFAULT '{{}}',
            exemplo_url TEXT NOT NULL DEFAULT '',
            primeira_vez_em TEXT,
            ultima_vez_em TEXT,
            observacao TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS dominio_suspeito_status"
        " ON dominio_suspeito (status)"
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS dominio_ignorado (
            dominio TEXT PRIMARY KEY
        )
        """
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS dominio_execucao (
            dominio TEXT NOT NULL,
            execucao_id {id_execucao} NOT NULL,
            criadora_id {id_execucao},
            aparicoes INTEGER NOT NULL DEFAULT 0,
            nota INTEGER NOT NULL DEFAULT 0,
            criada_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (dominio, execucao_id)
        )
        """
    )


def _criar_tabelas_reupload(conn):
    """Fase 5D: impressao de metadados, alertas, vigilancia e reincidencia."""
    pg = usando_postgresql()
    tipo_json = "JSONB" if pg else "TEXT"
    id_tipo = "BIGINT" if pg else "INTEGER"
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS impressao_candidato (
            candidato_id {id_tipo} PRIMARY KEY,
            criadora_id {id_tipo} NOT NULL,
            titulo_normalizado TEXT NOT NULL DEFAULT '',
            tokens {tipo_json} NOT NULL DEFAULT '[]',
            tipo_pagina TEXT NOT NULL DEFAULT 'pagina',
            n_arquivos INTEGER,
            tamanho_bytes BIGINT,
            dominio TEXT NOT NULL DEFAULT '',
            nome_base_casado TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS impressao_candidato_criadora"
        " ON impressao_candidato (criadora_id)"
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS possivel_reupload (
            id {pk},
            criadora_id {id_tipo} NOT NULL,
            candidato_novo_id {id_tipo} NOT NULL,
            candidato_origem_id {id_tipo} NOT NULL,
            nivel TEXT NOT NULL DEFAULT 'baixa',
            nota INTEGER NOT NULL DEFAULT 0,
            motivos {tipo_json} NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'novo',
            chave_grupo TEXT NOT NULL DEFAULT '',
            dominio TEXT NOT NULL DEFAULT '',
            acao_id {id_tipo},
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            revisado_em TEXT,
            revisado_por {id_tipo},
            UNIQUE (criadora_id, candidato_novo_id, candidato_origem_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS possivel_reupload_status"
        " ON possivel_reupload (criadora_id, status, criado_em)"
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS vigilancia (
            id {pk},
            criadora_id {id_tipo} NOT NULL,
            acao_id {id_tipo} NOT NULL UNIQUE,
            pedido_id {id_tipo},
            dominio TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL DEFAULT '',
            comeca_em TEXT NOT NULL,
            termina_em TEXT NOT NULL,
            frequencia_dias INTEGER NOT NULL DEFAULT 7,
            proxima_em TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ativa',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS vigilancia_ativa"
        " ON vigilancia (status, proxima_em)"
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS vigilancia_consulta (
            id {pk},
            vigilancia_id {id_tipo} NOT NULL,
            provedor TEXT NOT NULL DEFAULT '',
            modelo TEXT NOT NULL DEFAULT '',
            consulta_exata TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'executada',
            resultados INTEGER NOT NULL DEFAULT 0,
            motivo TEXT NOT NULL DEFAULT '',
            criada_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS vigilancia_consulta_vigilancia"
        " ON vigilancia_consulta (vigilancia_id, id)"
    )
    conn.execute(
        f"""
        CREATE TABLE IF NOT EXISTS dominio_reincidencia (
            criadora_id {id_tipo} NOT NULL,
            dominio TEXT NOT NULL,
            n_reuploads INTEGER NOT NULL DEFAULT 0,
            n_reincidencias INTEGER NOT NULL DEFAULT 0,
            primeira_em TEXT,
            ultima_em TEXT,
            reincidente INTEGER NOT NULL DEFAULT 0,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (criadora_id, dominio)
        )
        """
    )


def _migrar_reupload():
    """Colunas novas da Fase 5D, sem reescrever as tabelas existentes."""
    with conexao() as conn:
        if usando_postgresql():
            conn.execute(
                "ALTER TABLE dominio_suspeito ADD COLUMN IF NOT EXISTS"
                " n_reuploads INTEGER NOT NULL DEFAULT 0"
            )
            conn.execute(
                "ALTER TABLE pedido_remocao ADD COLUMN IF NOT EXISTS"
                " degrau_inicial TEXT NOT NULL DEFAULT ''"
            )
            return
        colunas = {
            coluna["name"] for coluna in conn.execute("PRAGMA table_info(dominio_suspeito)")
        }
        if "n_reuploads" not in colunas:
            conn.execute(
                "ALTER TABLE dominio_suspeito ADD COLUMN"
                " n_reuploads INTEGER NOT NULL DEFAULT 0"
            )
        colunas = {
            coluna["name"] for coluna in conn.execute("PRAGMA table_info(pedido_remocao)")
        }
        if "degrau_inicial" not in colunas:
            conn.execute(
                "ALTER TABLE pedido_remocao ADD COLUMN"
                " degrau_inicial TEXT NOT NULL DEFAULT ''"
            )


def _semear_dominios_iniciais():
    """Aplica o seed e o historico de buscas; falha nunca impede o boot.

    O seed traz a lista revisada; a reconstrucao garante que a tela de
    dominios mostre o que as buscas antigas ja tinham encontrado.
    """
    try:
        from app.core import dominios_suspeitos

        dominios_suspeitos.garantir_seed()
        dominios_suspeitos.reconstruir_dominios_vistos()
    except Exception:
        logger.exception("Falha ao semear a lista de dominios suspeitos")


def semear_dominios(itens, ignorados=(), origem="seed"):
    """Cria dominios que faltam sem tocar no que ja existe.

    Devolve um relatorio: `criados`, `mantidos` (ja existiam, qualquer status) e
    `conflitos` (existiam com outro status que o pedido). Nunca sobrescreve
    status, tipo, foco, uso_misto nem observacao de um dominio existente.
    """
    relatorio = {"criados": [], "mantidos": [], "conflitos": []}
    agora = _agora_utc()
    with conexao() as conn:
        for item in itens or ():
            dominio = (item.get("dominio") or "").strip().lower()
            if not dominio:
                continue
            tipo = item.get("tipo") if item.get("tipo") in TIPOS_DOMINIO else "outro"
            status = item.get("status") if item.get("status") in STATUS_DOMINIO else "sugerido"
            existente = conn.execute(
                "SELECT status FROM dominio_suspeito WHERE dominio = ?",
                (dominio,),
            ).fetchone()
            if existente is not None:
                relatorio["mantidos"].append(dominio)
                if existente["status"] != status:
                    relatorio["conflitos"].append(
                        {
                            "dominio": dominio,
                            "status_no_banco": existente["status"],
                            "status_pedido": status,
                        }
                    )
                continue
            conn.execute(
                """
                INSERT INTO dominio_suspeito
                    (dominio, tipo, status, origem, foco, prioridade, uso_misto,
                     motivos, observacao, primeira_vez_em, ultima_vez_em)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (dominio) DO NOTHING
                """,
                (
                    dominio,
                    tipo,
                    status,
                    (origem or "seed")[:20],
                    1 if item.get("foco") else 0,
                    int(item.get("prioridade") or 0),
                    1 if item.get("uso_misto") else 0,
                    _valor_json({}),
                    (item.get("observacao") or "")[:500],
                    agora,
                    agora,
                ),
            )
            relatorio["criados"].append(dominio)
        for dominio in ignorados or ():
            dominio = (dominio or "").strip().lower()
            if not dominio:
                continue
            conn.execute(
                "INSERT INTO dominio_ignorado (dominio) VALUES (?)"
                " ON CONFLICT (dominio) DO NOTHING",
                (dominio,),
            )
    return relatorio


def atualizar_dominio_admin(dominio: str, campos: dict) -> bool:
    """Atualiza so as colunas do console de dominios (K1)."""
    permitidos = {
        "tipo",
        "status",
        "foco",
        "prioridade",
        "uso_misto",
        "ativo",
        "observacao",
        "dominios_relacionados",
        "redireciona_para",
        "verificado_em",
    }
    atribuicoes = []
    parametros = []
    for campo, valor in (campos or {}).items():
        if campo not in permitidos:
            continue
        atribuicoes.append(f"{campo} = ?")
        parametros.append(valor)
    if not atribuicoes:
        return False
    parametros.append((dominio or "").strip().lower())
    with conexao() as conn:
        cur = conn.execute(
            f"UPDATE dominio_suspeito SET {', '.join(atribuicoes)} WHERE dominio = ?",
            tuple(parametros),
        )
        return cur.rowcount > 0


def dominios_foco() -> list[dict]:
    """Dominios de foco que entram em toda execucao de busca, por prioridade."""
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT dominio, tipo, prioridade, uso_misto
                FROM dominio_suspeito
                WHERE foco = 1 AND status <> 'rejeitado'
                ORDER BY prioridade DESC, dominio
                """
            ).fetchall()
        ]


def contar_removidos_do_dominio(dominio: str) -> int:
    dominio = (dominio or "").strip().lower()
    if not dominio:
        return 0
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT COUNT(*) AS total FROM leak_reports
            WHERE situacao = 'removido' AND lower(url) LIKE ?
            """,
            (f"%//{dominio}/%",),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def contar_reincidencias_do_dominio(dominio: str) -> int:
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COALESCE(SUM(n_reincidencias), 0) AS total"
            " FROM dominio_reincidencia WHERE dominio = ?",
            ((dominio or "").strip().lower(),),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def tempo_medio_remocao_dominio(dominio: str) -> float:
    """Media de dias entre o registro e a remocao; 0.0 quando nao ha dado."""
    dominio = (dominio or "").strip().lower()
    if not dominio:
        return 0.0
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT created_at, situacao_em FROM leak_reports
            WHERE situacao = 'removido' AND situacao_em IS NOT NULL
              AND lower(url) LIKE ?
            """,
            (f"%//{dominio}/%",),
        ).fetchall()
    duracoes = []
    for linha in linhas:
        try:
            inicio = _datetime_iso(linha["created_at"])
            fim = _datetime_iso(linha["situacao_em"])
        except (TypeError, ValueError):
            continue
        if inicio and fim and fim >= inicio:
            duracoes.append((fim - inicio).total_seconds() / 86400)
    return round(sum(duracoes) / len(duracoes), 1) if duracoes else 0.0


def _datetime_iso(valor):
    from datetime import datetime

    if not valor:
        return None
    texto = str(valor).replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(texto).replace(tzinfo=None)
    except ValueError:
        return None


def _dominio_com_motivos(linha) -> dict:
    item = dict(linha)
    motivos = item.get("motivos")
    if not isinstance(motivos, dict):
        try:
            motivos = json.loads(motivos or "{}")
        except (TypeError, ValueError):
            motivos = {}
    item["motivos"] = motivos if isinstance(motivos, dict) else {}
    item["nota"] = int(item["motivos"].get("nota") or 0)
    item["sinais"] = item["motivos"].get("sinais") or []
    item["foco"] = 1 if item.get("foco") else 0
    item["uso_misto"] = 1 if item.get("uso_misto") else 0
    item["prioridade"] = int(item.get("prioridade") or 0)
    item["ativo"] = item.get("ativo") or "desconhecido"
    return item


def obter_dominio_suspeito(dominio):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT dominio, tipo, status, origem, n_aparicoes,
                   n_execucoes_distintas, n_criadoras_distintas, n_confirmados,
                   n_falsos, n_reuploads, motivos, exemplo_url, primeira_vez_em,
                   ultima_vez_em, observacao, foco, prioridade, uso_misto,
                   dominios_relacionados, ativo, redireciona_para, verificado_em
            FROM dominio_suspeito WHERE dominio = ?
            """,
            ((dominio or "").strip().lower(),),
        ).fetchone()
    return _dominio_com_motivos(linha) if linha else None


def listar_dominios_suspeitos(status=None):
    consulta = """
        SELECT dominio, tipo, status, origem, n_aparicoes,
               n_execucoes_distintas, n_criadoras_distintas, n_confirmados,
               n_falsos, motivos, exemplo_url, primeira_vez_em,
               ultima_vez_em, observacao, foco, prioridade, uso_misto,
               dominios_relacionados, ativo, redireciona_para, verificado_em
        FROM dominio_suspeito
    """
    parametros = ()
    if status:
        consulta += " WHERE status = ?"
        parametros = (status,)
    consulta += " ORDER BY n_aparicoes DESC, dominio"
    with conexao() as conn:
        linhas = conn.execute(consulta, parametros).fetchall()
    return [_dominio_com_motivos(linha) for linha in linhas]


def listar_candidatos_para_dominios():
    """Candidatos com dominio, execucao e nome publico da criadora.

    Base para reconstruir a lista de dominios a partir do historico salvo,
    sem depender de uma nova busca. So entra o que pode ser contado: dominio
    preenchido e execucao registrada.
    """
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT s.dominio AS dominio, s.execucao_id AS execucao_id,
                   s.user_id AS criadora_id, s.url_normalizada AS url,
                   s.title AS titulo, s.snippet AS trecho,
                   u.public_name AS nome_publico, u.public_handle AS arroba
            FROM search_candidates s
            LEFT JOIN users u ON u.id = s.user_id
            WHERE s.dominio <> '' AND s.execucao_id IS NOT NULL
            ORDER BY s.execucao_id, s.dominio, s.id
            """
        ).fetchall()
    return [dict(linha) for linha in linhas]


def dominios_aprovados(tipos=None):
    consulta = (
        "SELECT dominio, tipo FROM dominio_suspeito WHERE status = 'aprovado'"
    )
    parametros = ()
    if tipos:
        marcadores = ", ".join("?" for _ in tipos)
        consulta += f" AND tipo IN ({marcadores})"
        parametros = tuple(tipos)
    consulta += " ORDER BY dominio"
    with conexao() as conn:
        return [dict(linha) for linha in conn.execute(consulta, parametros).fetchall()]


def dominio_ignorado(dominio):
    with conexao() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM dominio_ignorado WHERE dominio = ?",
                ((dominio or "").strip().lower(),),
            ).fetchone()
            is not None
        )


def listar_dominios_ignorados():
    with conexao() as conn:
        return [
            linha["dominio"]
            for linha in conn.execute(
                "SELECT dominio FROM dominio_ignorado ORDER BY dominio"
            ).fetchall()
        ]


def permitir_dominio(dominio):
    """Tira o dominio da lista de omitidos: ele volta a aparecer nas buscas."""
    dominio = (dominio or "").strip().lower()
    if not dominio:
        return False
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM dominio_ignorado WHERE dominio = ?", (dominio,)
        )
        return cur.rowcount > 0


def limpar_dominios_ignorados(dominios):
    """Remove da lista de omitidos os dominios que vieram de listas antigas."""
    total = 0
    with conexao() as conn:
        for dominio in dominios or ():
            dominio = (dominio or "").strip().lower()
            if not dominio:
                continue
            cur = conn.execute(
                "DELETE FROM dominio_ignorado WHERE dominio = ?", (dominio,)
            )
            total += cur.rowcount
    return total


def registrar_execucao_dominio(dominio, execucao_id, criadora_id, aparicoes, nota):
    """Guarda (uma vez por execucao) que o dominio apareceu, para as contagens."""
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO dominio_execucao
                (dominio, execucao_id, criadora_id, aparicoes, nota, criada_em)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (dominio, execucao_id) DO UPDATE SET
                criadora_id = excluded.criadora_id,
                aparicoes = CASE WHEN excluded.aparicoes > dominio_execucao.aparicoes
                    THEN excluded.aparicoes ELSE dominio_execucao.aparicoes END,
                nota = CASE WHEN excluded.nota > dominio_execucao.nota
                    THEN excluded.nota ELSE dominio_execucao.nota END
            """,
            (
                (dominio or "").strip().lower(),
                execucao_id,
                criadora_id,
                max(0, int(aparicoes or 0)),
                int(nota or 0),
                _agora_utc(),
            ),
        )


def contagens_do_dominio(dominio):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT COUNT(DISTINCT execucao_id) AS execucoes,
                   COUNT(DISTINCT criadora_id) AS criadoras,
                   COALESCE(SUM(aparicoes), 0) AS aparicoes
            FROM dominio_execucao WHERE dominio = ?
            """,
            ((dominio or "").strip().lower(),),
        ).fetchone()
    return {
        "execucoes": int(linha["execucoes"] or 0),
        "criadoras": int(linha["criadoras"] or 0),
        "aparicoes": int(linha["aparicoes"] or 0),
    }


def registrar_sugestao_dominio(
    dominio,
    nota,
    sinais,
    exemplo_url,
    contagens,
    observacao="",
    status="sugerido",
):
    """Cria ou atualiza o dominio visto numa busca.

    `status` e o estado calculado agora: `observado` (apareceu nas buscas, mas
    ainda sem sinais suficientes) ou `sugerido` (passou do limiar). Promove
    observado -> sugerido; nunca rebaixa nem mexe em aprovado/rejeitado.
    Devolve True quando o registro fica (ou ja estava) como `sugerido`.
    """
    dominio = (dominio or "").strip().lower()
    if not dominio:
        return False
    status = status if status in {"observado", "sugerido"} else "observado"
    agora = _agora_utc()
    motivos = _valor_json({"nota": int(nota or 0), "sinais": list(sinais or [])})
    with conexao() as conn:
        existente = conn.execute(
            "SELECT status FROM dominio_suspeito WHERE dominio = ?", (dominio,)
        ).fetchone()
        if existente is None:
            conn.execute(
                """
                INSERT INTO dominio_suspeito
                    (dominio, tipo, status, origem, n_aparicoes,
                     n_execucoes_distintas, n_criadoras_distintas, motivos,
                     exemplo_url, primeira_vez_em, ultima_vez_em, observacao)
                VALUES (?, 'outro', ?, 'auto', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dominio,
                    status,
                    int(contagens.get("aparicoes") or 0),
                    int(contagens.get("execucoes") or 0),
                    int(contagens.get("criadoras") or 0),
                    motivos,
                    (exemplo_url or "")[:1000],
                    agora,
                    agora,
                    (observacao or "")[:500],
                ),
            )
            return status == "sugerido"
        if existente["status"] not in {"observado", "sugerido"}:
            return False
        novo_status = (
            "sugerido"
            if status == "sugerido" or existente["status"] == "sugerido"
            else "observado"
        )
        conn.execute(
            """
            UPDATE dominio_suspeito SET
                status = ?,
                n_aparicoes = ?, n_execucoes_distintas = ?,
                n_criadoras_distintas = ?, motivos = ?,
                exemplo_url = CASE WHEN exemplo_url = '' THEN ? ELSE exemplo_url END,
                ultima_vez_em = ?,
                observacao = CASE WHEN observacao = '' THEN ? ELSE observacao END
            WHERE dominio = ? AND status IN ('observado', 'sugerido')
            """,
            (
                novo_status,
                int(contagens.get("aparicoes") or 0),
                int(contagens.get("execucoes") or 0),
                int(contagens.get("criadoras") or 0),
                motivos,
                (exemplo_url or "")[:1000],
                agora,
                (observacao or "")[:500],
                dominio,
            ),
        )
        return novo_status == "sugerido"


def atualizar_status_dominio(dominio, status, tipo=None, observacao=None):
    if status not in STATUS_DOMINIO:
        raise ValueError("Status de dominio invalido.")
    campos = ["status = ?", "origem = 'revisao'"]
    parametros = [status]
    if tipo:
        if tipo not in TIPOS_DOMINIO:
            raise ValueError("Tipo de dominio invalido.")
        campos.append("tipo = ?")
        parametros.append(tipo)
    if observacao is not None:
        campos.append("observacao = ?")
        parametros.append(observacao[:500])
    parametros.append((dominio or "").strip().lower())
    with conexao() as conn:
        cur = conn.execute(
            f"UPDATE dominio_suspeito SET {', '.join(campos)} WHERE dominio = ?",
            tuple(parametros),
        )
        return cur.rowcount > 0


def registrar_feedback_dominio(dominio, confirmado, limite=10):
    """Soma confirmado/falso e marca para revisao quando os falsos dominam."""
    dominio = (dominio or "").strip().lower()
    campo = "n_confirmados" if confirmado else "n_falsos"
    with conexao() as conn:
        cur = conn.execute(
            f"UPDATE dominio_suspeito SET {campo} = {campo} + 1 WHERE dominio = ?",
            (dominio,),
        )
        if cur.rowcount == 0:
            return False
        linha = conn.execute(
            "SELECT status, n_confirmados, n_falsos FROM dominio_suspeito"
            " WHERE dominio = ?",
            (dominio,),
        ).fetchone()
        if (
            linha["status"] == "aprovado"
            and int(linha["n_confirmados"] or 0) + int(linha["n_falsos"] or 0) >= limite
            and int(linha["n_falsos"] or 0) > int(linha["n_confirmados"] or 0)
        ):
            conn.execute(
                "UPDATE dominio_suspeito SET observacao = 'revisar' WHERE dominio = ?",
                (dominio,),
            )
        return True


def ajustar_feedback_dominio(dominio, confirmados=0, falsos=0):
    """Soma (ou subtrai) o feedback do dominio, sem deixar contador negativo."""
    dominio = (dominio or "").strip().lower()
    if not dominio or (not confirmados and not falsos):
        return False
    maior = "GREATEST" if usando_postgresql() else "MAX"
    with conexao() as conn:
        cur = conn.execute(
            f"""
            UPDATE dominio_suspeito
               SET n_confirmados = {maior}(0, n_confirmados + ?),
                   n_falsos = {maior}(0, n_falsos + ?)
             WHERE dominio = ?
            """,
            (int(confirmados), int(falsos), dominio),
        )
        return cur.rowcount > 0


def listar_candidatos_da_execucao(execucao_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT url, dominio, title AS titulo, snippet AS trecho
                FROM search_candidates WHERE execucao_id = ?
                """,
                (execucao_id,),
            ).fetchall()
        ]


def _migrar_paginas_oficiais_legadas():
    """Funde `sites_oficiais` (legado) em `pagina_oficial` e descarta a tabela.

    A lista de paginas oficiais tem uma fonte so: `pagina_oficial`, lida pela
    pontuacao, pelo onboarding e pelo admin. As linhas antigas com dono
    (`criadoras.user_id`) entram com `origem = 'catalogo'`; as que nao tem
    conta caem junto com as criadoras antigas, como ja acontecia.
    """
    with conexao() as conn:
        if usando_postgresql():
            existe = conn.execute(
                """
                SELECT 1 FROM information_schema.tables
                WHERE table_schema = current_schema()
                  AND table_name = 'sites_oficiais'
                """
            ).fetchone()
            colunas = {
                coluna["column_name"]
                for coluna in conn.execute(
                    """
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'sites_oficiais'
                    """
                ).fetchall()
            } if existe else set()
        else:
            existe = conn.execute(
                "SELECT 1 FROM sqlite_master"
                " WHERE type = 'table' AND name = 'sites_oficiais'"
            ).fetchone()
            colunas = {
                coluna["name"]
                for coluna in conn.execute("PRAGMA table_info(sites_oficiais)")
            } if existe else set()
        if not existe:
            return
        if {"criadora_id", "url"} <= colunas:
            antigas = conn.execute(
                """
                SELECT s.url, c.user_id
                FROM sites_oficiais s
                JOIN criadoras c ON c.id = s.criadora_id
                WHERE c.user_id IS NOT NULL
                """
            ).fetchall()
            for site in antigas:
                url = (site["url"] or "").strip()
                if not url:
                    continue
                dominio = (urlsplit(url).hostname or "").lower().removeprefix(
                    "www."
                )
                conn.execute(
                    """
                    INSERT INTO pagina_oficial (criadora_id, url, dominio, origem)
                    VALUES (?, ?, ?, 'catalogo')
                    ON CONFLICT (criadora_id, url) DO NOTHING
                    """,
                    (site["user_id"], url, dominio),
                )
        conn.execute("DROP TABLE sites_oficiais")


def _migrar_usuarios():
    with conexao() as conn:
        if usando_postgresql():
            conn.execute(
                "ALTER TABLE users ALTER COLUMN role SET DEFAULT 'cliente'"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS public_name TEXT"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS public_handle TEXT"
            )
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS tema TEXT NOT NULL DEFAULT 'claro'"
            )
            # Conta criada pelo Google nao tem senha: a coluna passa a aceitar
            # NULL. Nenhum hash existente e alterado.
            try:
                conn.execute(
                    "ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL"
                )
            except Exception:
                pass
        else:
            colunas = {
                coluna["name"] for coluna in conn.execute("PRAGMA table_info(users)")
            }
            if "public_name" not in colunas:
                conn.execute("ALTER TABLE users ADD COLUMN public_name TEXT")
            if "public_handle" not in colunas:
                conn.execute("ALTER TABLE users ADD COLUMN public_handle TEXT")
            if "tema" not in colunas:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN tema TEXT NOT NULL DEFAULT 'claro'"
                )
        conn.execute(
            "UPDATE users SET role = 'cliente' WHERE role = 'user'"
        )


def _migrar_identidade_externa():
    """Vinculo entre a conta e um provedor de login (hoje, Google)."""
    pg = usando_postgresql()
    pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    id_tipo = "BIGINT" if pg else "INTEGER"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS identidade_externa (
                id {pk},
                user_id {id_tipo} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                provedor TEXT NOT NULL,
                provedor_user_id TEXT NOT NULL,
                email TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (provedor, provedor_user_id),
                UNIQUE (user_id, provedor)
            )
            """
        )


def _migrar_criadoras():
    with conexao() as conn:
        if usando_postgresql():
            conn.execute("ALTER TABLE criadoras ADD COLUMN IF NOT EXISTS email TEXT")
            conn.execute("ALTER TABLE criadoras ADD COLUMN IF NOT EXISTS handle TEXT")
            conn.execute(
                "ALTER TABLE criadoras ADD COLUMN IF NOT EXISTS user_id BIGINT"
            )
        else:
            colunas = {
                coluna["name"]
                for coluna in conn.execute("PRAGMA table_info(criadoras)")
            }
            if "email" not in colunas:
                conn.execute("ALTER TABLE criadoras ADD COLUMN email TEXT")
            if "handle" not in colunas:
                conn.execute("ALTER TABLE criadoras ADD COLUMN handle TEXT")
            if "user_id" not in colunas:
                conn.execute("ALTER TABLE criadoras ADD COLUMN user_id INTEGER")
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS criadoras_user_id_unique
            ON criadoras (user_id)
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS criadoras_email_unique
            ON criadoras (lower(email))
            WHERE email IS NOT NULL AND email != ''
            """
        )


def _agora_utc():
    return datetime.now(timezone.utc).isoformat()


def criar_admin_se_ausente(username, email, password_hash):
    with conexao() as conn:
        if conn.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1").fetchone():
            return False
        existente = conn.execute(
            "SELECT id, role FROM users WHERE lower(username) = lower(?)",
            (username,),
        ).fetchone()
        if existente:
            if existente["role"] != "admin":
                raise ValueError(
                    "O login de administrador já está ocupado por uma conta não-admin."
                )
            return False
        conn.execute(
            """
            INSERT INTO users (username, email, password_hash, email_verified, role)
            VALUES (?, ?, ?, 1, 'admin')
            """,
            (username, email, password_hash),
        )
        return True


def criar_usuario(
    username, email, password_hash, public_name=None, public_handle=None
):
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO users (
                username, email, password_hash, role, public_name, public_handle
            )
            VALUES (?, ?, ?, 'cliente', ?, ?)
            RETURNING id
            """,
            (username, email, password_hash, public_name, public_handle),
        )
        user_id = cur.fetchone()["id"]
        _vincular_estrategia_padrao_na_conexao(conn, user_id)
        return user_id


def obter_usuario_por_login(login):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, username, email, password_hash, email_verified, role, tema
            FROM users WHERE lower(username) = lower(?)
               OR lower(email) = lower(?)
            LIMIT 1
            """,
            (login, login),
        ).fetchone()


def obter_usuario_por_email(email):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, username, email, password_hash, email_verified, role
            FROM users WHERE lower(email) = lower(?)
            """,
            (email,),
        ).fetchone()


def criar_usuario_sem_senha(username, email, public_name=None):
    """Conta nascida no login com Google: sem senha, e-mail ja confirmado."""
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO users (
                username, email, password_hash, email_verified, role, public_name
            )
            VALUES (?, ?, NULL, 1, 'cliente', ?)
            RETURNING id
            """,
            (username, email, public_name),
        )
        user_id = cur.fetchone()["id"]
        _vincular_estrategia_padrao_na_conexao(conn, user_id)
        return user_id


def obter_identidade_externa(provedor, provedor_user_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT user_id, email FROM identidade_externa
            WHERE provedor = ? AND provedor_user_id = ?
            """,
            (provedor, provedor_user_id),
        ).fetchone()


def identidade_externa_do_usuario(user_id, provedor):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT provedor_user_id FROM identidade_externa
            WHERE user_id = ? AND provedor = ?
            """,
            (user_id, provedor),
        ).fetchone()


def vincular_identidade_externa(user_id, provedor, provedor_user_id, email=""):
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO identidade_externa (user_id, provedor, provedor_user_id, email)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (provedor, provedor_user_id) DO NOTHING
            """,
            (user_id, provedor, provedor_user_id, email),
        )


def obter_usuario_por_id(user_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, username, email, email_verified, role, tema, public_name,
                   public_handle, created_at
            FROM users WHERE id = ?
            """,
            (user_id,),
        ).fetchone()


def listar_usuarios():
    with conexao() as conn:
        return conn.execute(
            """
            SELECT u.id, u.username, u.email, u.email_verified, u.role, u.plano,
                   u.public_name, u.public_handle, u.created_at, u.perfil_nome,
                   u.varredura_inicial_em, u.varredura_inicial_execucao_id,
                   e.nome AS estrategia_nome,
                   (SELECT id FROM criadoras WHERE user_id = u.id) AS criadora_id
            FROM users u
            LEFT JOIN estrategia_busca e ON e.id = u.estrategia_busca_id
            ORDER BY u.created_at DESC, u.id DESC
            """
        ).fetchall()


PAPEIS = {"admin", "cliente", "operador"}


def atualizar_perfil_usuario(user_id, role):
    if role not in PAPEIS:
        raise ValueError("Perfil de usuário inválido.")
    with conexao() as conn:
        _bloquear_usuarios(conn)
        _verificar_admin_restante(conn, user_id, role)
        cur = conn.execute(
            "UPDATE users SET role = ? WHERE id = ?",
            (role, user_id),
        )
        return cur.rowcount > 0


def definir_tema_usuario(user_id: int, tema: str) -> bool:
    """Guarda a preferencia de tema da pessoa (claro, escuro ou auto)."""
    from app.core import tema as tema_core

    valor = tema_core.normalizar(tema)
    if valor is None:
        raise ValueError("Tema inválido.")
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE users SET tema = ? WHERE id = ?",
            (valor, user_id),
        )
        return cur.rowcount > 0


def _bloquear_usuarios(conn):
    if usando_postgresql():
        conn.execute("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
    else:
        conn.execute("BEGIN IMMEDIATE")


def _verificar_admin_restante(conn, user_id, nova_role):
    usuario = conn.execute("SELECT role FROM users WHERE id = ?", (user_id,)).fetchone()
    if usuario and usuario["role"] == "admin" and nova_role != "admin":
        outro = conn.execute(
            "SELECT id FROM users WHERE role = 'admin' AND id != ? LIMIT 1",
            (user_id,),
        ).fetchone()
        if not outro:
            raise ValueError("É necessário manter pelo menos um administrador.")


def editar_usuario(user_id, username, email, public_name, public_handle, role,
                   password_hash=None):
    if role not in PAPEIS:
        raise ValueError("Perfil de usuário inválido.")
    with conexao() as conn:
        _bloquear_usuarios(conn)
        usuario = conn.execute(
            "SELECT email FROM users WHERE id = ?", (user_id,)
        ).fetchone()
        if not usuario:
            return None
        _verificar_admin_restante(conn, user_id, role)
        email_alterado = usuario["email"] != email
        conn.execute(
            """
            UPDATE users SET username = ?, email = ?, public_name = ?,
                public_handle = ?, role = ?,
                email_verified = CASE WHEN ? THEN 0 ELSE email_verified END,
                password_hash = COALESCE(?, password_hash)
            WHERE id = ?
            """,
            (username, email, public_name, public_handle, role, email_alterado,
             password_hash, user_id),
        )
        conn.execute(
            """
            UPDATE criadoras SET
                nome = CASE WHEN EXISTS (
                    SELECT 1 FROM criadoras outra
                    WHERE outra.nome = ? AND outra.id != criadoras.id
                ) THEN nome ELSE ? END,
                handle = ?, email = ?
            WHERE user_id = ?
            """,
            (public_name, public_name, public_handle, email, user_id),
        )
        if email_alterado:
            conn.execute("DELETE FROM auth_tokens WHERE user_id = ?", (user_id,))
        if email_alterado or password_hash:
            conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
        return email_alterado


def excluir_usuario(user_id):
    with conexao() as conn:
        _bloquear_usuarios(conn)
        if not conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone():
            return None
        _verificar_admin_restante(conn, user_id, None)
        fotos = [linha["arquivo"] for linha in conn.execute(
            "SELECT arquivo FROM user_search_photos WHERE user_id = ?", (user_id,)
        ).fetchall()]
        arquivos = [linha["arquivo"] for linha in conn.execute(
            """
            SELECT DISTINCT c.arquivo FROM conteudos c
            JOIN criadoras cr ON cr.id = c.criadora_id
            WHERE cr.user_id = ? AND NOT EXISTS (
                SELECT 1 FROM conteudos outro
                JOIN criadoras dona ON dona.id = outro.criadora_id
                WHERE outro.arquivo = c.arquivo
                  AND (dona.user_id IS NULL OR dona.user_id != ?)
            )
            """, (user_id, user_id)
        ).fetchall()]
        conn.execute(
            """DELETE FROM hashes WHERE conteudo_id IN (
                SELECT c.id FROM conteudos c JOIN criadoras cr ON cr.id = c.criadora_id
                WHERE cr.user_id = ?
            )""", (user_id,)
        )
        conn.execute("DELETE FROM conteudos WHERE criadora_id IN (SELECT id FROM criadoras WHERE user_id = ?)", (user_id,))
        conn.execute("DELETE FROM criadoras WHERE user_id = ?", (user_id,))
        conn.execute("UPDATE leak_reports SET reported_by = user_id WHERE reported_by = ? AND user_id != ?", (user_id, user_id))
        for snapshot in conn.execute(
            "SELECT user_id, payload_json FROM search_snapshots WHERE kind = 'busca' AND user_id != ?",
            (user_id,),
        ).fetchall():
            try:
                dados = json.loads(snapshot["payload_json"])
            except ValueError:
                logger.warning("Snapshot de busca inválido para usuário %s", snapshot["user_id"])
                continue
            if isinstance(dados, dict) and dados.get("target_user_id") == user_id:
                conn.execute(
                    "DELETE FROM search_snapshots WHERE user_id = ? AND kind = 'busca'",
                    (snapshot["user_id"],),
                )
        conn.execute("DELETE FROM app_settings WHERE name = ?", (f"vazamento_status_{user_id}",))
        conn.execute(
            "DELETE FROM perfil_descoberta WHERE criadora_id = ?", (user_id,)
        )
        conn.execute(
            "DELETE FROM telegram_cursor_criadora WHERE criadora_id = ?", (user_id,)
        )
        conn.execute("DELETE FROM consumo_api WHERE criadora_id = ?", (user_id,))
        _anonimizar_auditoria_usuario(conn, user_id)
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        return fotos, arquivos


def atualizar_perfil_busca(user_id, public_name, public_handle):
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE users
            SET public_name = ?, public_handle = ?
            WHERE id = ?
            """,
            (public_name, public_handle, user_id),
        )
        atualizado = cur.rowcount > 0
        conn.execute(
            """
            UPDATE criadoras
            SET nome = CASE
                WHEN EXISTS (SELECT 1 FROM criadoras outra
                             WHERE outra.nome = ? AND outra.id != criadoras.id)
                THEN nome ELSE ? END,
                handle = ?
            WHERE user_id = ?
            """,
            (public_name, public_name, public_handle, user_id),
        )
        return atualizado


def listar_usuarios_para_busca():
    """Lista contas, deixando as sem perfil de busca por último."""
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, username, public_name, public_handle
            FROM users
            ORDER BY (public_name IS NULL OR public_handle IS NULL),
                     LOWER(COALESCE(public_name, username)), username
            """
        ).fetchall()


def adicionar_foto_busca(user_id, arquivo, nome_original):
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO user_search_photos (user_id, arquivo, nome_original)
            VALUES (?, ?, ?)
            RETURNING id
            """,
            (user_id, arquivo, nome_original),
        )
        return cur.fetchone()["id"]


def listar_fotos_busca(user_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, user_id, arquivo, nome_original, created_at
            FROM user_search_photos
            WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
            """,
            (user_id,),
        ).fetchall()


def obter_foto_busca(foto_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, user_id, arquivo, nome_original
            FROM user_search_photos
            WHERE id = ?
            """,
            (foto_id,),
        ).fetchone()


def excluir_foto_busca(foto_id, user_id):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM user_search_photos WHERE id = ? AND user_id = ?",
            (foto_id, user_id),
        )
        return cur.rowcount > 0


LIMITE_PERFIS_PADRAO = 5
STATUS_PERFIL_MONITORADO = {"ativo", "pausado"}


def limite_perfis_monitorados(user_id=None) -> int:
    """Quantos perfis uma conta pode monitorar.

    Precedencia: variavel de ambiente, depois o plano da conta, depois
    app_settings (editavel sem deploy), depois o padrao do codigo.
    """
    do_ambiente = os.getenv("PERFIS_MONITORADOS_LIMITE", "").strip()
    if do_ambiente:
        try:
            return max(1, int(do_ambiente))
        except ValueError:
            pass
    if user_id:
        try:
            return _limites_do_usuario(user_id)["max_perfis"]
        except Exception:
            logger.warning("Plano do usuario %s indisponivel; usando o limite padrao", user_id)
    try:
        return max(
            1,
            int(
                obter_configuracao(
                    "perfis_monitorados_limite", str(LIMITE_PERFIS_PADRAO)
                )
            ),
        )
    except (TypeError, ValueError):
        return LIMITE_PERFIS_PADRAO


def listar_perfis_monitorados(criadora_id, status=None):
    sql = (
        "SELECT id, criadora_id, plataforma, arroba, status, criado_em,"
        " conferido_em, conferido_por, conferido_como,"
        " confirmado_pela_criadora_em, proximo_lembrete_em,"
        " confirmado_como, confirmacao_resumo"
        " FROM perfil_monitorado WHERE criadora_id = ?"
    )
    parametros = [criadora_id]
    if status:
        sql += " AND status = ?"
        parametros.append(status)
    sql += " ORDER BY plataforma, arroba"
    with conexao() as conn:
        return conn.execute(sql, parametros).fetchall()


def obter_perfil_monitorado(perfil_id, criadora_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, criadora_id, plataforma, arroba, status, conferido_em,
                   conferido_por, conferido_como,
                   confirmado_pela_criadora_em, proximo_lembrete_em,
                   confirmado_como, confirmacao_resumo
            FROM perfil_monitorado
            WHERE id = ? AND criadora_id = ?
            """,
            (perfil_id, criadora_id),
        ).fetchone()


def adicionar_perfil_monitorado(criadora_id, plataforma, arroba, status="ativo"):
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO perfil_monitorado (criadora_id, plataforma, arroba, status)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (criadora_id, plataforma, arroba) DO NOTHING
            RETURNING id
            """,
            (criadora_id, plataforma, arroba, status),
        )
        registro = cur.fetchone()
        return registro["id"] if registro else None


def atualizar_status_perfil_monitorado(perfil_id, criadora_id, status):
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE perfil_monitorado SET status = ?
            WHERE id = ? AND criadora_id = ?
            """,
            (status, perfil_id, criadora_id),
        )
        return cur.rowcount > 0


def excluir_perfil_monitorado(perfil_id, criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM perfil_monitorado WHERE id = ? AND criadora_id = ?",
            (perfil_id, criadora_id),
        )
        return cur.rowcount > 0


def listar_variantes_nome(criadora_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, criadora_id, texto, ativo, origem, criado_em
            FROM nome_variante
            WHERE criadora_id = ?
            ORDER BY ativo DESC, texto
            """,
            (criadora_id,),
        ).fetchall()


def adicionar_variante_nome(criadora_id, texto, origem="manual", ativo=True):
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO nome_variante (criadora_id, texto, ativo, origem)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (criadora_id, texto) DO NOTHING
            RETURNING id
            """,
            (criadora_id, texto, 1 if ativo else 0, origem),
        )
        registro = cur.fetchone()
        return registro["id"] if registro else None


def atualizar_variante_nome(variante_id, criadora_id, ativo):
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE nome_variante SET ativo = ?
            WHERE id = ? AND criadora_id = ?
            """,
            (1 if ativo else 0, variante_id, criadora_id),
        )
        return cur.rowcount > 0


def excluir_variante_nome(variante_id, criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM nome_variante WHERE id = ? AND criadora_id = ?",
            (variante_id, criadora_id),
        )
        return cur.rowcount > 0


def listar_paginas_oficiais(criadora_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, criadora_id, url, dominio, origem, criado_em
            FROM pagina_oficial
            WHERE criadora_id = ?
            ORDER BY dominio, url
            """,
            (criadora_id,),
        ).fetchall()


def adicionar_pagina_oficial(criadora_id, url, dominio, origem="manual"):
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO pagina_oficial (criadora_id, url, dominio, origem)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (criadora_id, url) DO NOTHING
            RETURNING id
            """,
            (criadora_id, url, dominio, origem),
        )
        registro = cur.fetchone()
        return registro["id"] if registro else None


def remover_pagina_oficial(criadora_id, url):
    """Remove uma pagina oficial; quem chama reabre os candidatos ligados."""
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM pagina_oficial WHERE criadora_id = ? AND url = ?",
            (criadora_id, url),
        )
        return cur.rowcount > 0


STATUS_CANDIDATO = {"pending", "leaked", "not_me", "official", "unsure"}
SITUACOES_REMOCAO = {"no_ar", "em_remocao", "removido"}


def adicionar_candidato(
    user_id, url, title, source, snippet, thumbnail, engine, phash
):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO search_candidates (
                user_id, url, title, source, snippet, thumbnail, engine, phash,
                url_normalizada, primeira_vez_em, ultima_vez_em
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (user_id, url) DO NOTHING
            RETURNING id
            """,
            (
                user_id, url, title, source, snippet, thumbnail, engine, phash,
                url, agora, agora,
            ),
        )
        registro = cur.fetchone()
        return registro["id"] if registro else None


def listar_candidatos(user_id, status=None):
    consulta = """
        SELECT id, user_id, url, title, source, snippet, thumbnail, engine,
               phash, status, created_at, execucao_id, url_normalizada, dominio,
               nota, motivos_json, classificacao, primeira_vez_em, ultima_vez_em,
               novo_para_criadora, chave_grupo, consulta_log_id, posicao_busca,
               nota_criadora,
               (SELECT modelo FROM consulta_log
                 WHERE id = search_candidates.consulta_log_id) AS consulta_modelo,
               (SELECT consulta_exata FROM consulta_log
                 WHERE id = search_candidates.consulta_log_id) AS consulta_texto
        FROM search_candidates
        WHERE user_id = ?
    """
    parametros = [user_id]
    if status:
        consulta += " AND status = ?"
        parametros.append(status)
    consulta += " ORDER BY created_at DESC, id DESC"
    with conexao() as conn:
        return conn.execute(consulta, tuple(parametros)).fetchall()


def listar_candidatos_revisao(user_id, status=None, nota_minima=None):
    """Candidatos ordenados por nota, com os novos primeiro no empate."""
    consulta = """
        SELECT id, user_id, url, title, source, snippet, thumbnail, engine,
               phash, status, created_at, execucao_id, url_normalizada, dominio,
               nota, motivos_json, classificacao, primeira_vez_em, ultima_vez_em,
               novo_para_criadora, chave_grupo, consulta_log_id, posicao_busca,
               nota_criadora, resposta_bruta_json,
               (SELECT modelo FROM consulta_log
                 WHERE id = search_candidates.consulta_log_id) AS consulta_modelo,
               (SELECT consulta_exata FROM consulta_log
                 WHERE id = search_candidates.consulta_log_id) AS consulta_texto
        FROM search_candidates
        WHERE user_id = ?
    """
    parametros = [user_id]
    if status:
        consulta += " AND status = ?"
        parametros.append(status)
    if nota_minima is not None:
        consulta += " AND nota >= ?"
        parametros.append(nota_minima)
    consulta += (
        " ORDER BY nota DESC, novo_para_criadora DESC,"
        " COALESCE(ultima_vez_em, created_at) DESC, id DESC"
    )
    with conexao() as conn:
        return conn.execute(consulta, tuple(parametros)).fetchall()


def urls_conhecidas(user_id):
    with conexao() as conn:
        return {
            linha["url"]
            for linha in conn.execute(
                "SELECT url FROM search_candidates WHERE user_id = ?", (user_id,)
            ).fetchall()
        }


def criar_busca_execucao(
    criadora_id,
    provedor,
    termos,
    *,
    status="rodando",
    origem="manual",
    agendamento_id=None,
):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO busca_execucao
                (criadora_id, provedor, termos_json, status, origem,
                 agendamento_id, criada_em, iniciada_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                criadora_id,
                provedor,
                _valor_json(list(termos)),
                status,
                origem,
                agendamento_id,
                agora,
                agora if status == "rodando" else None,
            ),
        )
        return cur.fetchone()["id"]


def reservar_execucao(execucao_id):
    """Poe a execucao em 'rodando' de forma atomica.

    Falso quando outro worker (ou outra tentativa nossa) ja pegou a linha: e a
    trava que impede a mesma execucao rodar duas vezes depois de um reinicio.
    """
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE busca_execucao
               SET status = 'rodando', iniciada_em = ?
             WHERE id = ? AND status = 'na_fila'
            """,
            (_agora_utc(), execucao_id),
        )
        return cur.rowcount > 0


def finalizar_busca_execucao(
    execucao_id,
    *,
    status,
    resumo=None,
    erro="",
    motivo_falha="",
    erro_instagram=None,
):
    campos = [
        "status = ?",
        "resumo_json = ?",
        "erro = ?",
        "motivo_falha = ?",
        "concluida_em = ?",
    ]
    parametros = [
        status,
        _valor_json(resumo or {}),
        (erro or "")[:2000],
        (motivo_falha or "")[:40],
        _agora_utc(),
    ]
    if erro_instagram is not None:
        campos.append("erro_instagram = ?")
        parametros.append((erro_instagram or "")[:2000])
    parametros.append(execucao_id)
    with conexao() as conn:
        conn.execute(
            f"UPDATE busca_execucao SET {', '.join(campos)} WHERE id = ?",
            tuple(parametros),
        )


def registrar_duracao_execucao(execucao_id, duracao_ms):
    with conexao() as conn:
        conn.execute(
            "UPDATE busca_execucao SET duracao_ms = ? WHERE id = ?",
            (int(max(0, duracao_ms)), execucao_id),
        )


def execucao_em_andamento(criadora_id):
    """Execucao que ainda vai rodar ou esta rodando agora."""
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, status, origem FROM busca_execucao
            WHERE criadora_id = ? AND status IN ('na_fila', 'rodando')
            ORDER BY id DESC LIMIT 1
            """,
            (criadora_id,),
        ).fetchone()
    return dict(linha) if linha else None


def contar_execucoes_desde(criadora_id, desde_iso):
    """Buscas desta criadora desde o inicio do dia local (qualquer status).

    Falha conta como tentativa: o limite diario tambem protege contra um erro
    que se repete a cada clique.
    """
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT COUNT(*) AS total FROM busca_execucao
            WHERE criadora_id = ? AND criada_em >= ?
            """,
            (criadora_id, desde_iso),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def _execucao_com_resumo(registro):
    registro = dict(registro)
    valor = registro.get("resumo_json")
    if not isinstance(valor, (dict, list)):
        try:
            registro["resumo_json"] = json.loads(valor or "{}")
        except (TypeError, ValueError):
            registro["resumo_json"] = {}
    return registro


def ultima_execucao(criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, criadora_id, provedor, status, origem, erro, motivo_falha,
                   erro_instagram, resumo_json, criada_em, iniciada_em,
                   concluida_em, duracao_ms
            FROM busca_execucao
            WHERE criadora_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (criadora_id,),
        ).fetchone()
    return _execucao_com_resumo(linha) if linha else None


def listar_execucoes_criadora(criadora_id, limite=30):
    """Historico do agendamento: data, provedor, buscas, novos, duracao, erro."""
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT id, provedor, status, origem, erro, motivo_falha,
                   erro_instagram, resumo_json, criada_em, iniciada_em,
                   concluida_em, duracao_ms
            FROM busca_execucao
            WHERE criadora_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (criadora_id, int(limite)),
        ).fetchall()
    return [_execucao_com_resumo(linha) for linha in linhas]


def marcar_execucoes_abandonadas(minutos=60):
    """Fecha execucoes que ficaram presas em na_fila/rodando.

    Acontece quando o container morre no meio; sem isso a criadora ficaria
    bloqueada por uma execucao que nunca termina. O motivo deixa claro que nao
    foi o provedor, e sim uma interrupcao.
    """
    limite = datetime.now(timezone.utc) - timedelta(minutes=int(minutos))
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE busca_execucao
               SET status = 'erro', motivo_falha = 'interrompida',
                   erro = 'A execucao foi interrompida antes de terminar.',
                   concluida_em = ?
             WHERE status IN ('na_fila', 'rodando')
               AND COALESCE(iniciada_em, criada_em) < ?
            """,
            (_agora_utc(), limite.isoformat()),
        )
        return cur.rowcount


def atualizar_busca_execucao(
    execucao_id, *, status=None, erro_instagram=None, erro=None, resumo=None
):
    campos = []
    parametros = []
    if status is not None:
        campos.append("status = ?")
        parametros.append(status)
        if status in {"concluida", "erro"}:
            campos.append("concluida_em = ?")
            parametros.append(_agora_utc())
    if erro_instagram is not None:
        campos.append("erro_instagram = ?")
        parametros.append(erro_instagram[:2000])
    if erro is not None:
        campos.append("erro = ?")
        parametros.append(erro[:2000])
    if resumo is not None:
        campos.append("resumo_json = ?")
        parametros.append(_valor_json(resumo))
    if not campos:
        return False
    parametros.append(execucao_id)
    with conexao() as conn:
        cur = conn.execute(
            f"UPDATE busca_execucao SET {', '.join(campos)} WHERE id = ?",
            tuple(parametros),
        )
        return cur.rowcount > 0


def obter_busca_execucao(execucao_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, criadora_id, provedor, termos_json, status, origem,
                   agendamento_id, iniciada_em, duracao_ms, motivo_falha,
                   erro_instagram, erro, resumo_json, criada_em, concluida_em
            FROM busca_execucao WHERE id = ?
            """,
            (execucao_id,),
        ).fetchone()
    if not linha:
        return None
    registro = dict(linha)
    for chave in ("termos_json", "resumo_json"):
        valor = registro.get(chave)
        if isinstance(valor, (dict, list)):
            continue
        try:
            registro[chave] = json.loads(valor or "{}")
        except (TypeError, ValueError):
            registro[chave] = [] if chave == "termos_json" else {}
    return registro


# ------------------------------------------------------------- agendamento

LIMITE_BUSCAS_DIA_PADRAO = 4


def limite_buscas_por_dia(user_id=None) -> int:
    """Buscas diarias por criadora: ambiente, plano, app_settings, depois 4."""
    do_ambiente = os.getenv("BUSCAS_POR_DIA_LIMITE", "").strip()
    if do_ambiente:
        try:
            return max(1, int(do_ambiente))
        except ValueError:
            pass
    if user_id:
        try:
            return _limites_do_usuario(user_id)["buscas_dia"]
        except Exception:
            logger.warning("Plano do usuario %s indisponivel; usando o limite padrao", user_id)
    valor = obter_configuracao("buscas_por_dia_limite", "").strip()
    if valor:
        try:
            return max(1, int(valor))
        except ValueError:
            pass
    return LIMITE_BUSCAS_DIA_PADRAO


def salvar_agendamento_busca(
    criadora_id, frequencia, hora, dia_semana, proxima_em, ativo=1
):
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO agendamento_busca
                (criadora_id, frequencia, hora, dia_semana, ativo, proxima_em,
                 criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (criadora_id) DO UPDATE SET
                frequencia = excluded.frequencia,
                hora = excluded.hora,
                dia_semana = excluded.dia_semana,
                ativo = excluded.ativo,
                proxima_em = excluded.proxima_em,
                atualizado_em = excluded.atualizado_em
            """,
            (
                criadora_id,
                frequencia,
                int(hora),
                int(dia_semana),
                int(ativo),
                proxima_em,
                agora,
                agora,
            ),
        )


def obter_agendamento_busca(criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, criadora_id, frequencia, hora, dia_semana, ativo,
                   proxima_em, ultima_em, criado_em, atualizado_em
            FROM agendamento_busca WHERE criadora_id = ?
            """,
            (criadora_id,),
        ).fetchone()
    return dict(linha) if linha else None


def desativar_agendamento_busca(criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE agendamento_busca SET ativo = 0, atualizado_em = ?
            WHERE criadora_id = ?
            """,
            (_agora_utc(), criadora_id),
        )
        return cur.rowcount > 0


def listar_agendamentos_vencidos(agora_iso, limite=20):
    """Agendamentos ativos cuja hora ja passou, com a criadora junto."""
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT a.id AS agendamento_id, a.criadora_id, a.frequencia, a.hora,
                   a.dia_semana, a.proxima_em, u.username, u.public_name,
                   u.public_handle
            FROM agendamento_busca a
            JOIN users u ON u.id = a.criadora_id
            WHERE a.ativo = 1 AND a.proxima_em <= ?
            ORDER BY a.proxima_em
            LIMIT ?
            """,
            (agora_iso, int(limite)),
        ).fetchall()
    return [dict(linha) for linha in linhas]


def reservar_agendamento_busca(agendamento_id, proxima_esperada, proxima_nova):
    """Avanca a proxima execucao so se ninguem avancou antes.

    Devolve True para exatamente um chamador. E o que impede dois ticks do
    scheduler (ou um reinicio no meio) de enfileirarem a mesma busca duas vezes.
    """
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE agendamento_busca
               SET proxima_em = ?, ultima_em = ?, atualizado_em = ?
             WHERE id = ? AND proxima_em = ? AND ativo = 1
            """,
            (proxima_nova, _agora_utc(), _agora_utc(), agendamento_id, proxima_esperada),
        )
        return cur.rowcount > 0


def registrar_consulta_log(
    execucao_id,
    modelo,
    consulta,
    parametros=None,
    posicoes=None,
    resposta_bruta=None,
    *,
    estrategia_id=0,
    estrategia_nome="",
    provedor="",
    modo="",
    chamadas=1,
    resultados=0,
    candidatos=0,
    escalada="",
):
    """Grava a consulta executada com o que ela usou e onde cada resultado veio.

    `posicoes` e a lista [{"url": ..., "posicao": 1}, ...] na ordem em que o
    provedor devolveu. O candidato guarda o id deste log em `consulta_log_id`.
    As colunas de rendimento (`card 10`) contam chamadas por provedor, os
    resultados brutos e os candidatos que passaram do corte.
    """
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO consulta_log (
                execucao_id, modelo, consulta_exata, parametros_json,
                posicoes_json, resposta_bruta_json, criada_em,
                estrategia_id, estrategia_nome, provedor, modo, chamadas,
                resultados, candidatos, escalada
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                execucao_id,
                (modelo or "")[:40],
                (consulta or "")[:1000],
                _valor_json(parametros or {}),
                _valor_json(posicoes or []),
                _valor_json(resposta_bruta or {}),
                _agora_utc(),
                int(estrategia_id or 0) or None,
                (estrategia_nome or "")[:120],
                (provedor or "")[:120],
                (modo or "")[:20],
                max(1, int(chamadas or 1)),
                int(resultados or 0),
                int(candidatos or 0),
                (escalada or "")[:40],
            ),
        )
        return cur.fetchone()["id"]


def definir_candidatos_consulta_log(log_id, total: int) -> None:
    """Quantos resultados da consulta passaram do corte e viraram candidato."""
    if not log_id:
        return
    with conexao() as conn:
        conn.execute(
            "UPDATE consulta_log SET candidatos = ? WHERE id = ?",
            (int(total or 0), int(log_id)),
        )


def listar_consulta_log(execucao_id):
    """Historico das consultas de uma execucao, na ordem em que rodaram."""
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT id, execucao_id, modelo, consulta_exata, parametros_json,
                       posicao_do_candidato, posicoes_json, criada_em
                FROM consulta_log WHERE execucao_id = ? ORDER BY id
                """,
                (execucao_id,),
            ).fetchall()
        ]


def salvar_arroba_descoberto(criadora_id, plataforma, arroba, origem=""):
    arroba = (arroba or "").strip().lstrip("@").lower()
    if not arroba:
        return False
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO arroba_descoberto
                (criadora_id, plataforma, arroba, origem)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (criadora_id, plataforma, arroba) DO UPDATE
            SET origem = excluded.origem
            """,
            (criadora_id, (plataforma or "").strip().lower(), arroba, origem[:500]),
        )
        return True


def listar_arrobas_descobertos(criadora_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT arroba, plataforma, origem
                FROM arroba_descoberto WHERE criadora_id = ?
                ORDER BY id
                """,
                (criadora_id,),
            ).fetchall()
        ]


def tipos_de_dominio():
    """Tipo cadastrado de cada dominio (a revisao humana vence a regra)."""
    with conexao() as conn:
        return {
            linha["dominio"]: linha["tipo"]
            for linha in conn.execute(
                "SELECT dominio, tipo FROM dominio_suspeito"
                " WHERE status <> 'rejeitado'"
            ).fetchall()
        }


def dominios_uso_misto() -> set[str]:
    with conexao() as conn:
        return {
            linha["dominio"]
            for linha in conn.execute(
                "SELECT dominio FROM dominio_suspeito WHERE uso_misto = 1"
            ).fetchall()
        }


def _contexto_tipo_fonte(criadora_id):
    """Perfis, variantes e dominios que a classificacao precisa."""
    from app.core import variantes_nome

    perfis = [dict(item) for item in listar_perfis_monitorados(criadora_id, status="ativo")]
    arrobas = [item["arroba"] for item in perfis]
    variantes = [
        linha["texto"]
        for linha in listar_variantes_nome(criadora_id)
        if int(linha["ativo"] or 0)
    ]
    return {
        "tipos_dominio": tipos_de_dominio(),
        "uso_misto": dominios_uso_misto(),
        "perfis": perfis,
        "arrobas": arrobas,
        "variantes": variantes,
        "nome_base": variantes_nome.nome_base(arrobas) if arrobas else "",
    }


def contexto_tipo_fonte(criadora_id):
    """Versao publica do contexto usado na classificacao (busca e revisao)."""
    return _contexto_tipo_fonte(criadora_id)


def salvar_candidatos_busca(criadora_id, execucao_id, candidatos):
    """Grava/atualiza candidatos sem tocar no status de revisao existente.

    Cada item traz url_normalizada, dominio, titulo, trecho, miniatura_url,
    provedor, nota, motivos, classificacao e resposta_bruta. O tipo da fonte e
    calculado aqui (URL + cadastro), e um perfil igual a um perfil da criadora
    entra como `official`. Devolve (novos, atualizados).
    """
    if not candidatos:
        return 0, 0
    from app.core import tipo_fonte as tipo_fonte_core

    conhecidas = urls_conhecidas(criadora_id)
    novos = atualizados = 0
    agora = _agora_utc()
    contexto = _contexto_tipo_fonte(criadora_id)
    with conexao() as conn:
        for item in candidatos:
            url = item["url_normalizada"]
            fonte = item.get("tipo_fonte")
            if not isinstance(fonte, dict) or not fonte.get("tipo_fonte"):
                fonte = tipo_fonte_core.classificar(url, **contexto)
            status_inicial = (
                "official" if fonte.get("relacao_perfil") == "igual" else "pending"
            )
            try:
                conn.execute(
                    """
                    INSERT INTO search_candidates (
                        user_id, url, title, source, snippet, thumbnail, engine,
                        phash, status, created_at, execucao_id, url_normalizada,
                        dominio, nota, motivos_json, classificacao,
                        primeira_vez_em, ultima_vez_em, resposta_bruta_json,
                        novo_para_criadora, chave_grupo, consulta_log_id,
                        posicao_busca, tipo_fonte, plataforma, perfil_arroba,
                        tipo_pagina, relacao_perfil
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (user_id, url) DO UPDATE SET
                        title = excluded.title,
                        source = excluded.source,
                        snippet = excluded.snippet,
                        thumbnail = excluded.thumbnail,
                        engine = excluded.engine,
                        execucao_id = excluded.execucao_id,
                        url_normalizada = excluded.url_normalizada,
                        dominio = excluded.dominio,
                        nota = excluded.nota,
                        motivos_json = excluded.motivos_json,
                        classificacao = excluded.classificacao,
                        ultima_vez_em = excluded.ultima_vez_em,
                        resposta_bruta_json = excluded.resposta_bruta_json,
                        novo_para_criadora = ?,
                        chave_grupo = excluded.chave_grupo,
                        consulta_log_id = excluded.consulta_log_id,
                        posicao_busca = excluded.posicao_busca,
                        tipo_fonte = excluded.tipo_fonte,
                        plataforma = excluded.plataforma,
                        perfil_arroba = excluded.perfil_arroba,
                        tipo_pagina = excluded.tipo_pagina,
                        relacao_perfil = excluded.relacao_perfil
                    """,
                    (
                        criadora_id,
                        url,
                        (item.get("titulo") or "Resultado")[:500],
                        (item.get("origem") or item.get("dominio") or "")[:200],
                        (item.get("trecho") or "")[:4000],
                        item.get("miniatura_url") or "",
                        item.get("provedor") or "",
                        status_inicial,
                        agora,
                        execucao_id,
                        url,
                        item.get("dominio") or "",
                        int(item.get("nota") or 0),
                        _valor_json(item.get("motivos") or []),
                        item.get("classificacao") or "indefinido",
                        agora,
                        agora,
                        _valor_json(item.get("resposta_bruta") or {}),
                        True,
                        item.get("chave_grupo") or "",
                        item.get("consulta_log_id"),
                        item.get("posicao_busca"),
                        fonte.get("tipo_fonte") or "",
                        fonte.get("plataforma") or "",
                        fonte.get("perfil_arroba") or "",
                        fonte.get("tipo_pagina") or "",
                        fonte.get("relacao_perfil") or "",
                        False,
                    ),
                )
            except Exception:
                logger.exception("Falha ao salvar candidato %s", url)
                continue
            log_id = item.get("consulta_log_id")
            posicao = item.get("posicao_busca")
            if log_id and posicao:
                conn.execute(
                    "UPDATE consulta_log SET posicao_do_candidato = ?"
                    " WHERE id = ? AND (posicao_do_candidato IS NULL"
                    " OR posicao_do_candidato > ?)",
                    (posicao, log_id, posicao),
                )
            if url in conhecidas:
                atualizados += 1
            else:
                novos += 1
                conhecidas.add(url)
    return novos, atualizados


def contar_candidatos_por_tipo_fonte(user_id, status=None):
    """Contadores por tipo da fonte para o console e para as abas da revisao."""
    consulta = (
        "SELECT COALESCE(tipo_fonte, '') AS tipo, COUNT(*) AS total"
        " FROM search_candidates WHERE user_id = ?"
    )
    parametros = [user_id]
    if status:
        consulta += " AND status = ?"
        parametros.append(status)
    consulta += " GROUP BY COALESCE(tipo_fonte, '')"
    with conexao() as conn:
        linhas = conn.execute(consulta, tuple(parametros)).fetchall()
    return {(linha["tipo"] or "outro"): int(linha["total"] or 0) for linha in linhas}


def registrar_perfil_falso(criadora_id, candidato_id, url, plataforma, arroba):
    """Fila do operador: a criadora disse que o perfil parecido e uma copia."""
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO perfil_falso
                (criadora_id, candidato_id, url, plataforma, arroba, status,
                 criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?, 'novo', ?, ?)
            ON CONFLICT (criadora_id, candidato_id) DO UPDATE SET
                url = excluded.url,
                plataforma = excluded.plataforma,
                arroba = excluded.arroba,
                status = CASE WHEN perfil_falso.status = 'novo'
                              THEN 'novo' ELSE perfil_falso.status END,
                atualizado_em = excluded.atualizado_em
            """,
            (
                criadora_id,
                int(candidato_id),
                (url or "")[:1000],
                (plataforma or "")[:40],
                (arroba or "")[:80],
                agora,
                agora,
            ),
        )
        return True


def listar_perfis_falsos(criadora_id=None, status=None):
    consulta = (
        "SELECT id, criadora_id, candidato_id, url, plataforma, arroba, status,"
        " criado_em, atualizado_em FROM perfil_falso"
    )
    condicoes = []
    parametros = []
    if criadora_id:
        condicoes.append("criadora_id = ?")
        parametros.append(criadora_id)
    if status:
        condicoes.append("status = ?")
        parametros.append(status)
    if condicoes:
        consulta += " WHERE " + " AND ".join(condicoes)
    consulta += " ORDER BY criado_em DESC, id DESC"
    with conexao() as conn:
        return [
            dict(linha) for linha in conn.execute(consulta, tuple(parametros)).fetchall()
        ]


def atualizar_status_perfil_falso(perfil_id, status, criadora_id=None):
    if status not in {"novo", "em_analise", "tratado", "descartado"}:
        raise ValueError("Status invalido.")
    consulta = "UPDATE perfil_falso SET status = ?, atualizado_em = ? WHERE id = ?"
    parametros = [status, _agora_utc(), int(perfil_id)]
    if criadora_id:
        consulta += " AND criadora_id = ?"
        parametros.append(criadora_id)
    with conexao() as conn:
        cur = conn.execute(consulta, tuple(parametros))
        return cur.rowcount > 0


def contar_candidatos_por_status(user_id):
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT status, COUNT(*) AS total
            FROM search_candidates WHERE user_id = ?
            GROUP BY status
            """,
            (user_id,),
        ).fetchall()
    return {linha["status"]: linha["total"] for linha in linhas}


def contar_candidatos_abaixo_do_limiar(user_id, limiar):
    """Pendentes que ficaram abaixo da nota minima e nao entram na fila."""
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT COUNT(*) AS total FROM search_candidates
            WHERE user_id = ? AND status = 'pending' AND COALESCE(nota, 0) < ?
            """,
            (user_id, int(limiar)),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


# Item que a imagem deixou em dúvida entra na fila mesmo com a nota de texto
# abaixo do corte: é o que a revisão com imagem mostrava na tela separada.
_IMAGEM_EM_DUVIDA = (
    "EXISTS (SELECT 1 FROM avaliacao_candidato av_img"
    " WHERE av_img.candidato_id = search_candidates.id"
    " AND av_img.criadora_id = search_candidates.user_id"
    " AND av_img.faixa IN ('duvida', 'sem_imagem'))"
)


def _filtros_revisao(
    user_id,
    *,
    status="",
    nota_minima=None,
    nota_maxima=None,
    engine="",
    dominio="",
    desde_iso="",
    tipo_fonte="",
    incluir_descartados=False,
    sinais_fortes=None,
    incluir_imagem_em_duvida=False,
):
    condicoes = ["user_id = ?"]
    parametros = [user_id]
    if status:
        condicoes.append("status = ?")
        parametros.append(status)
    if nota_minima is not None:
        extras = []
        extras_parametros = []
        if sinais_fortes:
            # A pista mais forte da fila não pode sumir só porque a nota ficou
            # abaixo do corte.
            condicao_forte, extras_fortes = sinais_fortes
            extras.append(condicao_forte)
            extras_parametros.extend(extras_fortes)
        if incluir_imagem_em_duvida:
            extras.append(_IMAGEM_EM_DUVIDA)
        if extras:
            condicoes.append(
                f"(COALESCE(nota, 0) >= ? OR {' OR '.join(extras)})"
            )
            parametros.append(int(nota_minima))
            parametros.extend(extras_parametros)
        else:
            condicoes.append("COALESCE(nota, 0) >= ?")
            parametros.append(int(nota_minima))
    if nota_maxima is not None:
        condicoes.append("COALESCE(nota, 0) <= ?")
        parametros.append(int(nota_maxima))
    if engine:
        condicoes.append("engine = ?")
        parametros.append(engine)
    if dominio:
        condicoes.append("dominio = ?")
        parametros.append(dominio)
    if desde_iso:
        condicoes.append("COALESCE(ultima_vez_em, created_at) >= ?")
        parametros.append(desde_iso)
    if tipo_fonte == "conteudo":
        condicoes.append("COALESCE(tipo_fonte, '') <> 'rede_social'")
    elif tipo_fonte == "perfis":
        condicoes.append("COALESCE(tipo_fonte, '') = 'rede_social'")
    elif tipo_fonte:
        condicoes.append("COALESCE(tipo_fonte, '') = ?")
        parametros.append(tipo_fonte)
    if not incluir_descartados:
        # Perfil de rede social sem relacao com a criadora nao entra na fila.
        condicoes.append(
            "(COALESCE(tipo_fonte, '') <> 'rede_social'"
            " OR COALESCE(relacao_perfil, '') <> 'sem_relacao')"
        )
    return " AND ".join(condicoes), parametros


def listar_candidatos_revisao_filtrada(
    user_id,
    *,
    status="pending",
    nota_minima=None,
    nota_maxima=None,
    engine="",
    dominio="",
    desde_iso="",
    ordem="nota",
    limite=2000,
    tipo_fonte="",
    incluir_descartados=False,
    sinais_fortes=None,
    incluir_imagem_em_duvida=False,
):
    """Fila de revisao com os filtros da tela (sempre por criadora).

    A paginacao acontece depois do agrupamento por `chave_grupo`, entao aqui
    vem a lista inteira (limitada) em vez de uma pagina de linhas.
    """
    where, parametros = _filtros_revisao(
        user_id,
        status=status,
        nota_minima=nota_minima,
        nota_maxima=nota_maxima,
        engine=engine,
        dominio=dominio,
        desde_iso=desde_iso,
        tipo_fonte=tipo_fonte,
        incluir_descartados=incluir_descartados,
        sinais_fortes=sinais_fortes,
        incluir_imagem_em_duvida=incluir_imagem_em_duvida,
    )
    parametros_ordem = []
    if ordem == "recentes":
        ordenacao = (
            " ORDER BY COALESCE(ultima_vez_em, created_at) DESC, nota DESC,"
            " search_candidates.id DESC"
        )
    elif ordem == "prioridade" and sinais_fortes:
        # Traz os sinais fortes primeiro para o limite não cortá-los.
        condicao_forte, parametros_ordem = sinais_fortes
        ordenacao = (
            f" ORDER BY CASE WHEN {condicao_forte} THEN 0 ELSE 1 END,"
            " nota DESC, novo_para_criadora DESC,"
            " COALESCE(ultima_vez_em, created_at) DESC, search_candidates.id DESC"
        )
    else:
        ordenacao = (
            " ORDER BY nota DESC, novo_para_criadora DESC,"
            " COALESCE(ultima_vez_em, created_at) DESC, search_candidates.id DESC"
        )
    consulta = f"""
        SELECT search_candidates.id, user_id, url, title, source, snippet,
               thumbnail, engine, phash, status, created_at, execucao_id,
               url_normalizada, dominio, nota, search_candidates.motivos_json,
               classificacao, primeira_vez_em, ultima_vez_em,
               novo_para_criadora, chave_grupo, consulta_log_id, posicao_busca,
               nota_criadora, tipo_fonte, plataforma, perfil_arroba,
               tipo_pagina, relacao_perfil, resposta_bruta_json,
               av.faixa AS imagem_faixa, av.nota_imagem,
               av.explicacao AS imagem_explicacao,
               (SELECT modelo FROM consulta_log
                 WHERE id = search_candidates.consulta_log_id) AS consulta_modelo,
               (SELECT consulta_exata FROM consulta_log
                 WHERE id = search_candidates.consulta_log_id) AS consulta_texto
        FROM search_candidates
        LEFT JOIN avaliacao_candidato av
               ON av.candidato_id = search_candidates.id
        WHERE {where}
        {ordenacao}
        LIMIT ?
    """
    with conexao() as conn:
        return conn.execute(
            consulta,
            tuple(parametros) + tuple(parametros_ordem) + (int(limite),),
        ).fetchall()


def contar_candidatos_revisao_filtrada(
    user_id,
    *,
    status="pending",
    nota_minima=None,
    nota_maxima=None,
    engine="",
    dominio="",
    desde_iso="",
    tipo_fonte="",
    incluir_descartados=False,
    sinais_fortes=None,
    incluir_imagem_em_duvida=False,
):
    where, parametros = _filtros_revisao(
        user_id,
        status=status,
        nota_minima=nota_minima,
        nota_maxima=nota_maxima,
        engine=engine,
        dominio=dominio,
        desde_iso=desde_iso,
        tipo_fonte=tipo_fonte,
        incluir_descartados=incluir_descartados,
        sinais_fortes=sinais_fortes,
        incluir_imagem_em_duvida=incluir_imagem_em_duvida,
    )
    with conexao() as conn:
        linha = conn.execute(
            f"SELECT COUNT(*) AS total FROM search_candidates WHERE {where}",
            tuple(parametros),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def dominios_com_candidatos(user_id, status="pending"):
    """Dominios da fila para o filtro da tela, do maior para o menor."""
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT dominio, COUNT(*) AS total
                FROM search_candidates
                WHERE user_id = ? AND status = ? AND dominio <> ''
                GROUP BY dominio
                ORDER BY total DESC, dominio
                LIMIT 60
                """,
                (user_id, status),
            ).fetchall()
        ]


def contar_painel_revisao(user_id, limiar):
    """Contadores do painel: fila, nao sei, e a situacao dos vazados."""
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT
              SUM(CASE WHEN status = 'pending' AND COALESCE(nota, 0) >= ?
                       THEN 1 ELSE 0 END) AS novos,
              SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pendentes,
              SUM(CASE WHEN status = 'unsure' THEN 1 ELSE 0 END) AS nao_sei,
              SUM(CASE WHEN status = 'not_me' THEN 1 ELSE 0 END) AS nao_e,
              SUM(CASE WHEN status = 'official' THEN 1 ELSE 0 END) AS oficiais
            FROM search_candidates WHERE user_id = ?
            """,
            (int(limiar), user_id),
        ).fetchone()
        situacoes = {
            item["situacao"] or "no_ar": int(item["total"] or 0)
            for item in conn.execute(
                """
                SELECT situacao, COUNT(*) AS total FROM leak_reports
                WHERE user_id = ? GROUP BY situacao
                """,
                (user_id,),
            ).fetchall()
        }
    return {
        "novos": int((linha["novos"] if linha else 0) or 0),
        "pendentes": int((linha["pendentes"] if linha else 0) or 0),
        "nao_sei": int((linha["nao_sei"] if linha else 0) or 0),
        "nao_e": int((linha["nao_e"] if linha else 0) or 0),
        "oficiais": int((linha["oficiais"] if linha else 0) or 0),
        "no_ar": situacoes.get("no_ar", 0),
        "em_remocao": situacoes.get("em_remocao", 0),
        "removidos": situacoes.get("removido", 0),
    }


def candidatos_para_conversao(user_id, limite=5000):
    """Amostra recente da criadora para o resumo de acerto por faixa."""
    with conexao() as conn:
        return conn.execute(
            """
            SELECT search_candidates.status, tipo_fonte, relacao_perfil,
                   search_candidates.motivos_json,
                   av.faixa AS imagem_faixa, av.nota_imagem
            FROM search_candidates
            LEFT JOIN avaliacao_candidato av
                   ON av.candidato_id = search_candidates.id
            WHERE search_candidates.user_id = ?
            ORDER BY search_candidates.id DESC
            LIMIT ?
            """,
            (int(user_id), int(limite)),
        ).fetchall()


def situacoes_leaks(user_id):
    """Situacao de remocao por URL, para a fila de "No ar"."""
    with conexao() as conn:
        return {
            linha["url"]: (linha["situacao"] or "no_ar")
            for linha in conn.execute(
                "SELECT url, situacao FROM leak_reports WHERE user_id = ?",
                (user_id,),
            ).fetchall()
        }


def atualizar_situacao_leak(user_id, url, situacao):
    if situacao not in SITUACOES_REMOCAO:
        raise ValueError("Situacao de remocao invalida.")
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE leak_reports SET situacao = ?, situacao_em = ?
            WHERE user_id = ? AND url = ?
            """,
            (situacao, _agora_utc(), user_id, url),
        )
        return cur.rowcount > 0


def site_vazado_existe(user_id, url):
    with conexao() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM leak_reports WHERE user_id = ? AND url = ?",
                (user_id, url),
            ).fetchone()
            is not None
        )


def remover_site_vazado(user_id, url):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM leak_reports WHERE user_id = ? AND url = ?",
            (user_id, url),
        )
        return cur.rowcount > 0


def ignorar_dominio(dominio):
    dominio = (dominio or "").strip().lower()
    if not dominio:
        return False
    with conexao() as conn:
        conn.execute(
            "INSERT INTO dominio_ignorado (dominio) VALUES (?)"
            " ON CONFLICT (dominio) DO NOTHING",
            (dominio,),
        )
    return True


def remover_dominio_suspeito(dominio):
    """Apaga o dominio da lista e o historico de aparicoes por execucao."""
    dominio = (dominio or "").strip().lower()
    if not dominio:
        return False
    with conexao() as conn:
        conn.execute(
            "DELETE FROM dominio_execucao WHERE dominio = ?", (dominio,)
        )
        cur = conn.execute(
            "DELETE FROM dominio_suspeito WHERE dominio = ?", (dominio,)
        )
        return cur.rowcount > 0


_COLUNAS_CANDIDATO = """
    id, user_id, url, title, source, snippet, thumbnail, engine, phash, status,
    created_at, execucao_id, url_normalizada, dominio, nota, motivos_json,
    classificacao, primeira_vez_em, ultima_vez_em, novo_para_criadora,
    chave_grupo, consulta_log_id, posicao_busca, nota_criadora
"""


def contar_candidatos_dominio_status(user_id, dominio, status):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT COUNT(*) AS total FROM search_candidates
            WHERE user_id = ? AND dominio = ? AND status = ?
            """,
            (user_id, dominio, status),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def _lista_json(valor):
    """Lista vinda de JSONB (PostgreSQL) ou de texto JSON (SQLite de teste)."""
    if isinstance(valor, list):
        return valor
    try:
        dados = json.loads(valor or "[]")
    except (TypeError, ValueError):
        return []
    return dados if isinstance(dados, list) else []


def listar_execucoes(limite=30):
    """Execucoes de busca com as consultas de cada uma, mais recentes primeiro.

    Cada consulta traz quantos resultados o provedor devolveu e quantos
    candidatos ficaram na Valida, para saber qual modelo achou o que.
    """
    with conexao() as conn:
        execucoes = conn.execute(
            """
            SELECT execucao_id, MIN(criada_em) AS inicio, MAX(criada_em) AS fim
            FROM consulta_log
            WHERE execucao_id IS NOT NULL
            GROUP BY execucao_id
            ORDER BY MAX(id) DESC
            LIMIT ?
            """,
            (int(limite),),
        ).fetchall()
        resultado = []
        for execucao in execucoes:
            linhas = conn.execute(
                """
                SELECT c.id, c.modelo, c.consulta_exata, c.criada_em, c.posicoes_json,
                       (SELECT COUNT(*) FROM search_candidates s
                         WHERE s.consulta_log_id = c.id) AS candidatos
                FROM consulta_log c
                WHERE c.execucao_id = ?
                ORDER BY c.id
                """,
                (execucao["execucao_id"],),
            ).fetchall()
            consultas = []
            for linha in linhas:
                consultas.append(
                    {
                        "id": linha["id"],
                        "modelo": (linha["modelo"] or "").strip(),
                        "consulta": linha["consulta_exata"],
                        "criada_em": linha["criada_em"],
                        "resultados": len(_lista_json(linha["posicoes_json"])),
                        "candidatos": int(linha["candidatos"] or 0),
                    }
                )
            resultado.append(
                {
                    "execucao_id": execucao["execucao_id"],
                    "inicio": execucao["inicio"],
                    "fim": execucao["fim"],
                    "consultas": consultas,
                    "resultados": sum(item["resultados"] for item in consultas),
                    "candidatos": sum(item["candidatos"] for item in consultas),
                }
            )
    return resultado


def rendimento_por_modelo(limite_execucoes=20):
    """Yield por modelo no `consulta_log`: consultas, resultados e candidatos.

    Lê as últimas execuções e soma por modelo (M1–M5 e L1, a busca por
    imagem). `aproveitamento` é quantos resultados viraram candidato na Valida;
    é o número que mostra se vale manter um modelo ligado.
    """
    agregado: dict[str, dict] = {}
    for execucao in listar_execucoes(limite_execucoes):
        for consulta in execucao["consultas"]:
            modelo = consulta.get("modelo") or "—"
            item = agregado.setdefault(
                modelo,
                {"modelo": modelo, "consultas": 0, "resultados": 0, "candidatos": 0},
            )
            item["consultas"] += 1
            item["resultados"] += int(consulta.get("resultados") or 0)
            item["candidatos"] += int(consulta.get("candidatos") or 0)
    for item in agregado.values():
        item["aproveitamento"] = (
            item["candidatos"] / item["resultados"] if item["resultados"] else 0.0
        )
    return sorted(agregado.values(), key=lambda item: item["modelo"])


def obter_candidato(candidate_id, user_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, user_id, url, title, source, snippet, thumbnail, engine,
                   phash, status, created_at, dominio, nota, motivos_json,
                   chave_grupo, novo_para_criadora, nota_criadora
            FROM search_candidates WHERE id = ? AND user_id = ?
            """,
            (candidate_id, user_id),
        ).fetchone()


def atualizar_status_candidato(candidate_id, user_id, status):
    if status not in STATUS_CANDIDATO:
        raise ValueError("Status de candidato inválido.")
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE search_candidates SET status = ?, reviewed_at = ?"
            " WHERE id = ? AND user_id = ?",
            (status, _agora_utc(), candidate_id, user_id),
        )
        return cur.rowcount > 0


def salvar_nota_criadora(candidate_id, user_id, texto):
    """Mensagem opcional da criadora junto do "não sei", só para a equipe."""
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE search_candidates SET nota_criadora = ?"
            " WHERE id = ? AND user_id = ?",
            ((texto or "").strip()[:500], candidate_id, user_id),
        )
        return cur.rowcount > 0


def listar_todos_candidatos():
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, user_id, url, engine, phash, status
            FROM search_candidates
            """
        ).fetchall()


def contar_sites_vazados_por_usuario():
    with conexao() as conn:
        return {
            linha["user_id"]: linha["total"]
            for linha in conn.execute(
                "SELECT user_id, COUNT(*) AS total FROM leak_reports GROUP BY user_id"
            ).fetchall()
        }


def adicionar_hash_oficial(user_id, url, phash):
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO official_image_hashes (user_id, url, phash)
            VALUES (?, ?, ?)
            ON CONFLICT (user_id, url) DO NOTHING
            RETURNING id
            """,
            (user_id, url, phash),
        )
        registro = cur.fetchone()
        return registro["id"] if registro else None


def remover_hash_oficial(user_id, url):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM official_image_hashes WHERE user_id = ? AND url = ?",
            (user_id, url),
        )
        return cur.rowcount > 0


def listar_hashes_oficiais(user_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT url, phash FROM official_image_hashes
            WHERE user_id = ? ORDER BY id
            """,
            (user_id,),
        ).fetchall()


def deve_buscar_instagram(user_id: int) -> bool:
    """Retorna True se nunca buscou ou se passou mais de 24h desde a ultima busca."""
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT ultima_busca_em FROM instagram_busca_controle
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
    if linha is None:
        return True
    ultima = linha["ultima_busca_em"]
    from datetime import datetime, timedelta, timezone

    try:
        data_ultima = datetime.fromisoformat(ultima)
    except ValueError:
        return True
    if data_ultima.tzinfo is None:
        data_ultima = data_ultima.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - data_ultima > timedelta(hours=24)


def registrar_busca_instagram(user_id: int) -> None:
    """Registra (ou atualiza) o timestamp da ultima busca de Instagram do usuario."""
    agora = datetime.now(timezone.utc).isoformat()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO instagram_busca_controle (user_id, ultima_busca_em)
            VALUES (?, ?)
            ON CONFLICT (user_id) DO UPDATE SET ultima_busca_em = excluded.ultima_busca_em
            """,
            (user_id, agora),
        )


def salvar_postagens_instagram(user_id: int, posts: list[dict]) -> int:
    """Salva shortcode, url, miniatura e phash de cada postagem do Instagram. Retorna quantas foram salvas."""
    from app.core import imagens

    salvos = 0
    with conexao() as conn:
        for post in posts:
            shortcode = post.get("shortcode") or post.get("codigo")
            url = post.get("url") or post.get("link")
            miniatura = post.get("miniatura") or ""
            phash = post.get("phash") or ""
            if not shortcode or not url:
                continue
            try:
                conn.execute(
                    """
                    INSERT INTO instagram_post_hashes (user_id, shortcode, url, miniatura, phash)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT (user_id, shortcode) DO UPDATE
                    SET url = excluded.url, miniatura = excluded.miniatura, phash = excluded.phash, criado_em = CURRENT_TIMESTAMP
                    """,
                    (user_id, shortcode, url, miniatura, phash),
                )
                salvos += 1
            except Exception:
                continue
    return salvos


def listar_postagens_instagram(user_id: int) -> list[dict]:
    """Lista postagens do Instagram salvas para o usuario."""
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT shortcode, url, miniatura, phash, criado_em
            FROM instagram_post_hashes
            WHERE user_id = ?
            ORDER BY criado_em DESC
            """,
            (user_id,),
        ).fetchall()
    return [dict(linha) for linha in linhas]


def obter_ultima_busca_instagram(user_id: int):
    """Retorna a data/hora da ultima busca de Instagram ou None."""
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT ultima_busca_em FROM instagram_busca_controle
            WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
    return linha["ultima_busca_em"] if linha else None


def adicionar_site_vazado(
    user_id,
    reported_by,
    url,
    title,
    source,
    snippet,
    thumbnail,
    engine,
    metadata,
):
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO leak_reports (
                user_id, reported_by, url, title, source, snippet,
                thumbnail, engine, metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (user_id, url) DO NOTHING
            RETURNING id
            """,
            (
                user_id,
                reported_by,
                url,
                title,
                source,
                snippet,
                thumbnail,
                engine,
                json.dumps(metadata, ensure_ascii=False),
            ),
        )
        registro = cur.fetchone()
        return registro["id"] if registro else None


def listar_sites_vazados(user_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT r.id, r.user_id, r.reported_by, r.url, r.title,
                   r.source, r.snippet, r.thumbnail, r.engine,
                   r.metadata_json, r.created_at, u.username AS reporter
            FROM leak_reports r
            JOIN users u ON u.id = r.reported_by
            WHERE r.user_id = ?
            ORDER BY r.created_at DESC, r.id DESC
            """,
            (user_id,),
        ).fetchall()


# Uma linha por usuário e tipo (upsert), então a tabela não cresce com o uso;
# a limpeza por updated_at remove usuários inativos.
RETENCAO_SNAPSHOTS = timedelta(days=30)


def salvar_snapshot_busca(user_id, kind, payload):
    agora = _agora_utc()
    limite = (datetime.now(timezone.utc) - RETENCAO_SNAPSHOTS).isoformat()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO search_snapshots (user_id, kind, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (user_id, kind) DO UPDATE
            SET payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
            """,
            (user_id, kind, json.dumps(payload, ensure_ascii=False, default=str), agora),
        )
        conn.execute("DELETE FROM search_snapshots WHERE updated_at < ?", (limite,))


def obter_snapshot_busca(user_id, kind):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT payload_json, updated_at FROM search_snapshots
            WHERE user_id = ? AND kind = ?
            """,
            (user_id, kind),
        ).fetchone()
    if not linha:
        return None
    try:
        return {"dados": json.loads(linha["payload_json"]), "updated_at": linha["updated_at"]}
    except ValueError:
        return None


def atualizar_senha(user_id, password_hash):
    with conexao() as conn:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (password_hash, user_id),
        )


def confirmar_email(user_id):
    with conexao() as conn:
        conn.execute("UPDATE users SET email_verified = 1 WHERE id = ?", (user_id,))


def remover_criadoras_sem_conta():
    """Remove registros antigos sem conta e retorna arquivos não compartilhados."""
    with conexao() as conn:
        arquivos = [
            linha["arquivo"] for linha in conn.execute(
                """
                SELECT DISTINCT c.arquivo FROM conteudos c
                JOIN criadoras cr ON cr.id = c.criadora_id
                WHERE cr.user_id IS NULL AND NOT EXISTS (
                    SELECT 1 FROM conteudos outro
                    JOIN criadoras dona ON dona.id = outro.criadora_id
                    WHERE outro.arquivo = c.arquivo AND dona.user_id IS NOT NULL
                )
                """
            ).fetchall()
        ]
        conn.execute(
            """DELETE FROM hashes WHERE conteudo_id IN (
                SELECT c.id FROM conteudos c JOIN criadoras cr ON cr.id = c.criadora_id
                WHERE cr.user_id IS NULL
            )"""
        )
        conn.execute(
            "DELETE FROM conteudos WHERE criadora_id IN (SELECT id FROM criadoras WHERE user_id IS NULL)"
        )
        conn.execute("DELETE FROM criadoras WHERE user_id IS NULL")
        return arquivos


def salvar_token_auth(token_hash, user_id, purpose, expires_at):
    with conexao() as conn:
        conn.execute(
            "DELETE FROM auth_tokens WHERE user_id = ? AND purpose = ?",
            (user_id, purpose),
        )
        conn.execute(
            """
            INSERT INTO auth_tokens (token_hash, user_id, purpose, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (token_hash, user_id, purpose, expires_at),
        )


def consumir_token_auth(token_hash, purpose):
    agora = _agora_utc()
    with conexao() as conn:
        token = conn.execute(
            """
            SELECT user_id, expires_at FROM auth_tokens
            WHERE token_hash = ? AND purpose = ?
            """,
            (token_hash, purpose),
        ).fetchone()
        if token is None:
            return None
        conn.execute("DELETE FROM auth_tokens WHERE token_hash = ?", (token_hash,))
        if token["expires_at"] <= agora:
            return None
        return token["user_id"]


def criar_sessao(token_hash, user_id, expires_at):
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO auth_sessions (token_hash, user_id, expires_at)
            VALUES (?, ?, ?)
            """,
            (token_hash, user_id, expires_at),
        )


def obter_usuario_da_sessao(token_hash):
    agora = _agora_utc()
    with conexao() as conn:
        return conn.execute(
            """
            SELECT u.id, u.username, u.email, u.role,
                   u.tema, u.public_name, u.public_handle
            FROM auth_sessions s JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ? AND s.expires_at > ?
            """,
            (token_hash, agora),
        ).fetchone()


def revogar_sessao(token_hash):
    with conexao() as conn:
        conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))


def revogar_sessoes_usuario(user_id):
    with conexao() as conn:
        conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))


def obter_segredo_sessao():
    import secrets

    with conexao() as conn:
        configurado = conn.execute(
            "SELECT value FROM app_settings WHERE name = 'session_secret'"
        ).fetchone()
        if configurado:
            return configurado["value"]
        segredo = secrets.token_urlsafe(48)
        conn.execute(
            "INSERT INTO app_settings (name, value) VALUES ('session_secret', ?)",
            (segredo,),
        )
        return segredo


def obter_configuracao(nome, padrao=""):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT value FROM app_settings WHERE name = ?", (nome,)
        ).fetchone()
    return linha["value"] if linha else padrao


def salvar_configuracao(nome, valor):
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (name, value) VALUES (?, ?)
            ON CONFLICT (name) DO UPDATE SET value = excluded.value
            """,
            (nome, valor),
        )


def salvar_status_busca_usuario(user_id, nome, valor):
    with conexao() as conn:
        if usando_postgresql():
            usuario = conn.execute(
                "SELECT id FROM users WHERE id = ? FOR KEY SHARE", (user_id,)
            ).fetchone()
        else:
            conn.execute("BEGIN IMMEDIATE")
            usuario = conn.execute(
                "SELECT id FROM users WHERE id = ?", (user_id,)
            ).fetchone()
        if not usuario:
            return False
        conn.execute(
            """INSERT INTO app_settings (name, value) VALUES (?, ?)
               ON CONFLICT (name) DO UPDATE SET value = excluded.value""",
            (nome, valor),
        )
        return True


def criar_criadora(nome):
    with conexao() as conn:
        if usando_postgresql():
            conn.execute(
                "INSERT INTO criadoras (nome) VALUES (?) ON CONFLICT DO NOTHING",
                (nome,),
            )
        else:
            conn.execute(
                "INSERT OR IGNORE INTO criadoras (nome) VALUES (?)", (nome,)
            )
        return conn.execute(
            "SELECT id FROM criadoras WHERE nome = ?", (nome,)
        ).fetchone()["id"]


def listar_criadoras():
    with conexao() as conn:
        return conn.execute(
            """
            SELECT c.id, c.nome, c.email, c.handle, c.user_id,
                   u.username, u.email_verified
            FROM criadoras c
            LEFT JOIN users u ON u.id = c.user_id
            ORDER BY c.nome
            """
        ).fetchall()


def criar_criadora_com_contato(nome, email, handle=None):
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO criadoras (nome, email, handle)
            VALUES (?, ?, ?)
            RETURNING id
            """,
            (nome, email or None, handle or None),
        )
        return cur.fetchone()["id"]


def atualizar_criadora_contato(criadora_id, nome, email, handle=None):
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE criadoras SET nome = ?, email = ?, handle = ?
            WHERE id = ? AND user_id IS NULL
            """,
            (nome, email or None, handle or None, criadora_id),
        )
        return cur.rowcount > 0


def listar_todas_paginas_oficiais(user_id=None):
    """Paginas oficiais de todas as contas (ou de uma), com o nome do dono."""
    consulta = """
        SELECT p.id, p.criadora_id, p.criadora_id AS user_id,
               COALESCE(NULLIF(u.public_name, ''), u.username) AS criadora,
               p.url, p.dominio, p.origem, p.criado_em
        FROM pagina_oficial p
        JOIN users u ON u.id = p.criadora_id
    """
    parametros = ()
    if user_id is not None:
        consulta += " WHERE p.criadora_id = ?"
        parametros = (user_id,)
    consulta += " ORDER BY criadora, p.url"
    with conexao() as conn:
        return conn.execute(consulta, parametros).fetchall()


def obter_criadora(criadora_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT c.id, c.nome, c.email, c.handle, c.user_id,
                   u.username, u.email_verified
            FROM criadoras c
            LEFT JOIN users u ON u.id = c.user_id
            WHERE c.id = ?
            """,
            (criadora_id,),
        ).fetchone()


def adicionar_conteudo(criadora_id, tipo, arquivo, nome_original, phashes):
    with conexao() as conn:
        cur = conn.execute(
            "INSERT INTO conteudos (criadora_id, tipo, arquivo, nome_original) "
            "VALUES (?, ?, ?, ?) RETURNING id",
            (criadora_id, tipo, arquivo, nome_original),
        )
        conteudo_id = cur.fetchone()["id"]
        for posicao, phash in enumerate(phashes):
            conn.execute(
                "INSERT INTO hashes (conteudo_id, posicao, phash) VALUES (?, ?, ?)",
                (conteudo_id, posicao, phash),
            )
        return conteudo_id


def listar_conteudos(user_id=None):
    consulta = """
        SELECT c.id, c.criadora_id, c.tipo, c.arquivo, c.nome_original,
               c.criado_em, cr.nome AS criadora
        FROM conteudos c
        JOIN criadoras cr ON cr.id = c.criadora_id
    """
    parametros = ()
    if user_id is not None:
        consulta += " WHERE cr.user_id = ?"
        parametros = (user_id,)
    consulta += " ORDER BY c.id DESC"
    with conexao() as conn:
        return conn.execute(consulta, parametros).fetchall()


def listar_conteudos_criadora(criadora_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, criadora_id, tipo, arquivo, nome_original, criado_em
            FROM conteudos
            WHERE criadora_id = ?
            ORDER BY id DESC
            """,
            (criadora_id,),
        ).fetchall()


def obter_conteudo(conteudo_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, criadora_id, arquivo, nome_original
            FROM conteudos WHERE id = ?
            """,
            (conteudo_id,),
        ).fetchone()


def excluir_conteudo(conteudo_id):
    with conexao() as conn:
        conteudo = conn.execute(
            "SELECT arquivo FROM conteudos WHERE id = ?", (conteudo_id,)
        ).fetchone()
        if conteudo is None:
            return None

        conn.execute("DELETE FROM hashes WHERE conteudo_id = ?", (conteudo_id,))
        conn.execute("DELETE FROM conteudos WHERE id = ?", (conteudo_id,))
        return conteudo["arquivo"]


def excluir_criadora(criadora_id):
    """Remove a criadora e seus sub-recursos. Retorna os arquivos a excluir."""
    with conexao() as conn:
        criadora = conn.execute(
            "SELECT id, user_id FROM criadoras WHERE id = ?", (criadora_id,)
        ).fetchone()
        if criadora is None:
            return None
        if criadora["user_id"] is not None:
            raise ValueError("criadora associada a conta")

        arquivos = [
            linha["arquivo"]
            for linha in conn.execute(
                "SELECT arquivo FROM conteudos WHERE criadora_id = ?", (criadora_id,)
            ).fetchall()
        ]
        conteudo_ids = [
            linha["id"]
            for linha in conn.execute(
                "SELECT id FROM conteudos WHERE criadora_id = ?", (criadora_id,)
            ).fetchall()
        ]
        for conteudo_id in conteudo_ids:
            conn.execute("DELETE FROM hashes WHERE conteudo_id = ?", (conteudo_id,))
        conn.execute("DELETE FROM conteudos WHERE criadora_id = ?", (criadora_id,))
        conn.execute("DELETE FROM sites_oficiais WHERE criadora_id = ?", (criadora_id,))
        conn.execute("DELETE FROM criadoras WHERE id = ?", (criadora_id,))
        return arquivos


def listar_hashes():
    with conexao() as conn:
        return conn.execute(
            """
            SELECT h.phash, h.posicao, c.id AS conteudo_id, c.arquivo, c.tipo,
                   cr.nome AS criadora
            FROM hashes h
            JOIN conteudos c ON c.id = h.conteudo_id
            JOIN criadoras cr ON cr.id = c.criadora_id
            """
        ).fetchall()


def listar_hashes_criadora_do_usuario(user_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT h.phash, h.posicao, c.id AS conteudo_id, c.arquivo, c.tipo,
                   cr.nome AS criadora
            FROM hashes h
            JOIN conteudos c ON c.id = h.conteudo_id
            JOIN criadoras cr ON cr.id = c.criadora_id
            WHERE cr.user_id = ?
            """,
            (user_id,),
        ).fetchall()

# --- Kit de remocao: contatos de abuso e pedidos da criadora ----------------

STATUS_PEDIDO_REMOCAO = ("a_enviar", "enviado", "aguardando", "removido", "recusado")
SITUACAO_POR_STATUS_PEDIDO = {
    "a_enviar": "em_remocao",
    "enviado": "em_remocao",
    "aguardando": "em_remocao",
    "removido": "removido",
    "recusado": "no_ar",
}


def _normalizar_dominio(dominio) -> str:
    return (dominio or "").strip().lower().removeprefix("www.")


def listar_contatos_abuso():
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, dominio, url_formulario, email, observacao, atualizado_em
            FROM contato_abuso_dominio ORDER BY dominio
            """
        ).fetchall()


def obter_contato_abuso(dominio):
    dominio = _normalizar_dominio(dominio)
    if not dominio:
        return None
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, dominio, url_formulario, email, observacao, atualizado_em
            FROM contato_abuso_dominio WHERE dominio = ?
            """,
            (dominio,),
        ).fetchone()


def salvar_contato_abuso(dominio, url_formulario="", email="", observacao=""):
    """Cadastro manual do admin: nada aqui e preenchido pelo codigo."""
    dominio = _normalizar_dominio(dominio)
    if not dominio or " " in dominio:
        raise ValueError("Informe o domínio do site (sem http e sem caminho).")
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO contato_abuso_dominio
                (dominio, url_formulario, email, observacao, atualizado_em)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (dominio) DO UPDATE SET
                url_formulario = excluded.url_formulario,
                email = excluded.email,
                observacao = excluded.observacao,
                atualizado_em = excluded.atualizado_em
            """,
            (
                dominio,
                (url_formulario or "").strip(),
                (email or "").strip(),
                (observacao or "").strip(),
                _agora_utc(),
            ),
        )
    return dominio


def excluir_contato_abuso(contato_id):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM contato_abuso_dominio WHERE id = ?", (contato_id,)
        )
        return cur.rowcount > 0


def _campo_json(valor, padrao):
    if isinstance(valor, (dict, list)):
        return valor
    try:
        return json.loads(valor or "")
    except (TypeError, ValueError):
        return padrao


def obter_cadeia_dominio(dominio):
    dominio = _normalizar_dominio(dominio)
    if not dominio:
        return None
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, dominio, resolvido_em, expira_em, ips, nameservers, cdn,
                   host_nome, host_abuse_email, host_origem, registrador_nome,
                   registrador_abuse_email, rdap_bruto, erro,
                   host_informado_pela_cdn, host_informado_em, atualizado_em
            FROM cadeia_dominio WHERE dominio = ?
            """,
            (dominio,),
        ).fetchone()
    if linha is None:
        return None
    registro = dict(linha)
    registro["ips"] = _campo_json(registro.get("ips"), [])
    registro["nameservers"] = _campo_json(registro.get("nameservers"), [])
    registro["rdap_bruto"] = _campo_json(registro.get("rdap_bruto"), {})
    return registro


def salvar_cadeia_dominio(dominio, dados):
    """Grava a consulta e, se CDN/hospedagem/registrador mudou, o historico."""
    from app.core import cadeia as cadeia_core

    dominio = _normalizar_dominio(dominio)
    if not dominio:
        raise ValueError("Domínio inválido.")
    agora = _agora_utc()
    registro = {
        "dominio": dominio,
        "resolvido_em": str(dados.get("resolvido_em") or agora),
        "expira_em": str(dados.get("expira_em") or ""),
        "ips": list(dados.get("ips") or []),
        "nameservers": list(dados.get("nameservers") or []),
        "cdn": (dados.get("cdn") or "").strip(),
        "host_nome": (dados.get("host_nome") or "").strip(),
        "host_abuse_email": (dados.get("host_abuse_email") or "").strip(),
        "host_origem": (dados.get("host_origem") or "").strip(),
        "registrador_nome": (dados.get("registrador_nome") or "").strip(),
        "registrador_abuse_email": (
            dados.get("registrador_abuse_email") or ""
        ).strip(),
        "rdap_bruto": dados.get("rdap_bruto") or {},
        "erro": (dados.get("erro") or "").strip(),
    }
    resumo = cadeia_core.resumo_historico(registro)
    with conexao() as conn:
        anterior_linha = conn.execute(
            """
            SELECT resumo FROM cadeia_historico WHERE dominio = ?
            ORDER BY resolvido_em DESC, id DESC LIMIT 1
            """,
            (dominio,),
        ).fetchone()
        anterior = (
            _campo_json(anterior_linha["resumo"], {}) if anterior_linha else None
        )
        if not anterior or cadeia_core.mudancas_entre(anterior, resumo):
            conn.execute(
                "INSERT INTO cadeia_historico (dominio, resolvido_em, resumo)"
                " VALUES (?, ?, ?)",
                (dominio, registro["resolvido_em"], _valor_json(resumo)),
            )
        conn.execute(
            """
            INSERT INTO cadeia_dominio
                (dominio, resolvido_em, expira_em, ips, nameservers, cdn,
                 host_nome, host_abuse_email, host_origem, registrador_nome,
                 registrador_abuse_email, rdap_bruto, erro, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (dominio) DO UPDATE SET
                resolvido_em = excluded.resolvido_em,
                expira_em = excluded.expira_em,
                ips = excluded.ips,
                nameservers = excluded.nameservers,
                cdn = excluded.cdn,
                host_nome = excluded.host_nome,
                host_abuse_email = excluded.host_abuse_email,
                host_origem = excluded.host_origem,
                registrador_nome = excluded.registrador_nome,
                registrador_abuse_email = excluded.registrador_abuse_email,
                rdap_bruto = excluded.rdap_bruto,
                erro = excluded.erro,
                atualizado_em = excluded.atualizado_em
            """,
            (
                dominio,
                registro["resolvido_em"],
                registro["expira_em"],
                _valor_json(registro["ips"]),
                _valor_json(registro["nameservers"]),
                registro["cdn"],
                registro["host_nome"],
                registro["host_abuse_email"],
                registro["host_origem"],
                registro["registrador_nome"],
                registro["registrador_abuse_email"],
                _valor_json(registro["rdap_bruto"]),
                registro["erro"],
                agora,
            ),
        )
    return obter_cadeia_dominio(dominio)


def listar_historico_cadeia(dominio, limite=5):
    dominio = _normalizar_dominio(dominio)
    if not dominio:
        return []
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT id, dominio, resolvido_em, resumo FROM cadeia_historico
            WHERE dominio = ? ORDER BY resolvido_em DESC, id DESC LIMIT ?
            """,
            (dominio, max(1, int(limite))),
        ).fetchall()
    return [
        {**dict(linha), "resumo": _campo_json(linha["resumo"], {})}
        for linha in linhas
    ]


def salvar_host_informado_pela_cdn(dominio, texto):
    """Campo manual: a hospedagem que a CDN informou depois do aviso.

    Texto vazio limpa o campo (volta a valer o RDAP/o aviso da CDN).
    """
    dominio = _normalizar_dominio(dominio)
    if not dominio:
        raise ValueError("Domínio inválido.")
    agora = _agora_utc()
    valor = (texto or "").strip()[:200]
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO cadeia_dominio
                (dominio, resolvido_em, host_informado_pela_cdn,
                 host_informado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (dominio) DO UPDATE SET
                host_informado_pela_cdn = excluded.host_informado_pela_cdn,
                host_informado_em = excluded.host_informado_em,
                atualizado_em = excluded.atualizado_em
            """,
            (dominio, agora, valor, agora if valor else None, agora),
        )
    return valor


def _dominio_da_url(url) -> str:
    """`leak_reports` guarda a URL; o dominio sai dela na hora de agrupar."""
    from urllib.parse import urlsplit

    try:
        host = urlsplit((url or "").strip()).hostname or ""
    except ValueError:
        host = ""
    return _normalizar_dominio(host)


def _leaks_da_criadora(user_id):
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT id, user_id, url, title, source, snippet, engine, situacao,
                   situacao_em, created_at
            FROM leak_reports WHERE user_id = ?
            ORDER BY created_at DESC, id DESC
            """,
            (user_id,),
        ).fetchall()
    return [{**dict(linha), "dominio": _dominio_da_url(linha["url"])} for linha in linhas]


def dominios_confirmados(user_id):
    """Dominios com pelo menos um link confirmado como vazamento."""
    contagens = {}
    for item in _leaks_da_criadora(user_id):
        registro = contagens.setdefault(
            item["dominio"], {"dominio": item["dominio"], "total": 0, "removidos": 0}
        )
        registro["total"] += 1
        if item["situacao"] == "removido":
            registro["removidos"] += 1
    return sorted(contagens.values(), key=lambda item: (-item["total"], item["dominio"]))


def listar_leaks_por_dominio(user_id, dominio):
    dominio = _normalizar_dominio(dominio)
    return [
        item
        for item in _leaks_da_criadora(user_id)
        if item["dominio"] == dominio
    ]


def obter_leak(user_id, url):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, user_id, url, title, source, snippet, engine,
                   situacao, situacao_em, created_at
            FROM leak_reports WHERE user_id = ? AND url = ?
            """,
            (user_id, url),
        ).fetchone()
    if linha is None:
        return None
    return {**dict(linha), "dominio": _dominio_da_url(linha["url"])}


def _atualizar_situacao_urls(conn, user_id, urls, situacao):
    if situacao not in SITUACOES_REMOCAO:
        raise ValueError("Situacao de remocao invalida.")
    for url in urls:
        conn.execute(
            """
            UPDATE leak_reports SET situacao = ?, situacao_em = ?
            WHERE user_id = ? AND url = ?
            """,
            (situacao, _agora_utc(), user_id, url),
        )


def criar_pedido_remocao(
    user_id,
    dominio,
    modelo,
    texto,
    contato_email,
    contato_url,
    provedor,
    itens,
    notas="",
    degrau_inicial="",
):
    """Cria um pedido que pode cobrir varios links do mesmo dominio.

    `degrau_inicial` existe para a reincidencia da Fase 5D: a escada comeca no
    degrau configurado (dia 4 por padrao), nao no dia 0.
    """
    urls = [item["url"] for item in itens]
    if not urls:
        raise ValueError("Escolha pelo menos um link para o pedido.")
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO pedido_remocao (
                user_id, dominio, status, modelo, texto, contato_email,
                contato_url, provedor, notas, degrau_inicial, criado_em,
                atualizado_em
            )
            VALUES (?, ?, 'a_enviar', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                user_id,
                _normalizar_dominio(dominio),
                modelo,
                texto,
                (contato_email or "").strip(),
                (contato_url or "").strip(),
                (provedor or "serpapi").strip(),
                (notas or "").strip(),
                (degrau_inicial or "").strip().lower(),
                agora,
                agora,
            ),
        )
        pedido_id = cur.fetchone()["id"]
        for item in itens:
            conn.execute(
                """
                INSERT INTO pedido_remocao_item (pedido_id, url, titulo)
                VALUES (?, ?, ?)
                ON CONFLICT (pedido_id, url) DO NOTHING
                """,
                (pedido_id, item["url"], item.get("titulo", "")),
            )
        conn.execute(
            "INSERT INTO pedido_remocao_evento (pedido_id, status, nota)"
            " VALUES (?, 'criado', ?)",
            (pedido_id, (notas or "").strip()),
        )
        _atualizar_situacao_urls(conn, user_id, urls, "em_remocao")
    return pedido_id


def listar_itens_pedido(pedido_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, pedido_id, url, titulo FROM pedido_remocao_item
            WHERE pedido_id = ? ORDER BY id
            """,
            (pedido_id,),
        ).fetchall()


def listar_eventos_pedido(pedido_id):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, pedido_id, status, nota, criado_em
            FROM pedido_remocao_evento WHERE pedido_id = ?
            ORDER BY criado_em, id
            """,
            (pedido_id,),
        ).fetchall()


def _pedido_com_itens(conn, linha):
    pedido = dict(linha)
    pedido["itens"] = [
        dict(item)
        for item in conn.execute(
            "SELECT id, url, titulo FROM pedido_remocao_item"
            " WHERE pedido_id = ? ORDER BY id",
            (pedido["id"],),
        ).fetchall()
    ]
    return pedido


def listar_pedidos_remocao(user_id, status=""):
    sql = (
        "SELECT id, user_id, dominio, status, modelo, contato_email,"
        " contato_url, provedor, notas, criado_em, atualizado_em, enviado_em,"
        " removido_em, checagem_em, checagem_resultado, proxima_checagem_em,"
        " sugestao_removido, degrau_inicial FROM pedido_remocao WHERE user_id = ?"
    )
    parametros = [user_id]
    if status:
        sql += " AND status = ?"
        parametros.append(status)
    sql += " ORDER BY criado_em DESC, id DESC"
    with conexao() as conn:
        return [
            _pedido_com_itens(conn, linha)
            for linha in conn.execute(sql, parametros).fetchall()
        ]


def obter_pedido_remocao(user_id, pedido_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, user_id, dominio, status, modelo, texto, contato_email,
                   contato_url, provedor, notas, criado_em, atualizado_em,
                   enviado_em, removido_em, checagem_em, checagem_resultado,
                   checagem_json, proxima_checagem_em, sugestao_removido,
                   degrau_inicial
            FROM pedido_remocao WHERE user_id = ? AND id = ?
            """,
            (user_id, pedido_id),
        ).fetchone()
        if linha is None:
            return None
        pedido = _pedido_com_itens(conn, linha)
        pedido["eventos"] = [
            dict(evento)
            for evento in conn.execute(
                "SELECT id, status, nota, criado_em FROM pedido_remocao_evento"
                " WHERE pedido_id = ? ORDER BY criado_em, id",
                (pedido_id,),
            ).fetchall()
        ]
        return pedido


def atualizar_pedido_status(
    user_id, pedido_id, status, nota="", proxima_checagem_em=None
):
    if status not in STATUS_PEDIDO_REMOCAO:
        raise ValueError("Status de pedido inválido.")
    agora = _agora_utc()
    with conexao() as conn:
        linha = conn.execute(
            "SELECT id, enviado_em FROM pedido_remocao WHERE user_id = ? AND id = ?",
            (user_id, pedido_id),
        ).fetchone()
        if linha is None:
            return None
        enviado_em = linha["enviado_em"]
        if status in ("enviado", "aguardando") and not enviado_em:
            enviado_em = agora
        removido_em = agora if status == "removido" else None
        prazo = proxima_checagem_em if status in ("enviado", "aguardando") else None
        # Removido/recusado encerram a sugestao pendente; os demais mantem.
        sugestao = 0 if status in ("removido", "recusado") else None
        conn.execute(
            """
            UPDATE pedido_remocao SET status = ?, atualizado_em = ?,
                enviado_em = ?, removido_em = ?, proxima_checagem_em = ?,
                sugestao_removido = COALESCE(?, sugestao_removido)
            WHERE user_id = ? AND id = ?
            """,
            (
                status,
                agora,
                enviado_em,
                removido_em,
                prazo,
                sugestao,
                user_id,
                pedido_id,
            ),
        )
        conn.execute(
            "INSERT INTO pedido_remocao_evento (pedido_id, status, nota)"
            " VALUES (?, ?, ?)",
            (pedido_id, status, (nota or "").strip()),
        )
        urls = [
            item["url"]
            for item in conn.execute(
                "SELECT url FROM pedido_remocao_item WHERE pedido_id = ?",
                (pedido_id,),
            ).fetchall()
        ]
        _atualizar_situacao_urls(
            conn, user_id, urls, SITUACAO_POR_STATUS_PEDIDO[status]
        )
    return obter_pedido_remocao(user_id, pedido_id)


def salvar_texto_pedido(user_id, pedido_id, texto):
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE pedido_remocao SET texto = ?, atualizado_em = ?"
            " WHERE user_id = ? AND id = ?",
            ((texto or "").strip(), _agora_utc(), user_id, pedido_id),
        )
        return cur.rowcount > 0


# --- Fila de derrubada ------------------------------------------------------

STATUS_DERRUBADA = (
    "pendente",
    "em_andamento",
    "removido",
    "recusado",
    "reapareceu",
)
SITUACAO_POR_STATUS_DERRUBADA = {
    "pendente": "no_ar",
    "em_andamento": "em_remocao",
    "removido": "removido",
    "recusado": "no_ar",
    "reapareceu": "no_ar",
}
STATUS_DERRUBADA_EM_USO = ("em_andamento", "removido")


def _ator_de(ator=None) -> tuple:
    dados = dict(ator) if ator else {}
    return (
        dados.get("id"),
        (dados.get("username") or dados.get("public_name") or "")[:80],
    )


def listar_itens_derrubada():
    """Todos os links confirmados, com o estado da fila e o plano da criadora."""
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT l.id, l.user_id, l.url, l.title, l.source, l.engine,
                   l.situacao, l.situacao_em, l.created_at, l.derrubada_status,
                   l.derrubada_canal, l.derrubada_atualizado_em,
                   u.username, u.public_name, u.public_handle, u.plano
            FROM leak_reports l
            JOIN users u ON u.id = l.user_id
            ORDER BY l.created_at ASC, l.id ASC
            """
        ).fetchall()
    return [dict(linha) for linha in linhas]


def obter_item_derrubada(item_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT l.id, l.user_id, l.url, l.title, l.source, l.engine,
                   l.situacao, l.situacao_em, l.created_at, l.derrubada_status,
                   l.derrubada_canal, l.derrubada_atualizado_em,
                   u.username, u.public_name, u.public_handle, u.plano
            FROM leak_reports l
            JOIN users u ON u.id = l.user_id
            WHERE l.id = ?
            """,
            (item_id,),
        ).fetchone()
    return dict(linha) if linha else None


def listar_eventos_derrubada(leak_id):
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT id, leak_id, status, canal, nota, ator_user_id, ator_label,
                   criado_em
            FROM derrubada_evento WHERE leak_id = ?
            ORDER BY criado_em ASC, id ASC
            """,
            (leak_id,),
        ).fetchall()
    return [dict(linha) for linha in linhas]


def contar_derrubadas_em_uso(criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(*) AS total FROM leak_reports"
            " WHERE user_id = ? AND derrubada_status IN ('em_andamento', 'removido')",
            (criadora_id,),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def atualizar_derrubada(leak_id, novo_status, *, canal="", nota="", ator=None):
    """Grava o novo status do item, espelha em `situacao` e guarda o evento.

    A validação de plano, autorização, cota e transição fica no serviço
    (`app.core.derrubadas`); aqui só grava o que foi autorizado.
    """
    if novo_status not in STATUS_DERRUBADA:
        raise ValueError("Status de derrubada inválido.")
    ator_id, ator_label = _ator_de(ator)
    agora = _agora_utc()
    with conexao() as conn:
        linha = conn.execute(
            "SELECT id, situacao, derrubada_canal FROM leak_reports WHERE id = ?",
            (leak_id,),
        ).fetchone()
        if linha is None:
            return None
        canal_final = (canal or "").strip().lower()[:40] or (
            linha["derrubada_canal"] or ""
        )
        nova_situacao = SITUACAO_POR_STATUS_DERRUBADA[novo_status]
        situacao_atual = linha["situacao"] or "no_ar"
        if nova_situacao != situacao_atual:
            conn.execute(
                """
                UPDATE leak_reports SET derrubada_status = ?,
                    derrubada_canal = ?, derrubada_atualizado_em = ?,
                    situacao = ?, situacao_em = ?
                WHERE id = ?
                """,
                (novo_status, canal_final, agora, nova_situacao, agora, leak_id),
            )
        else:
            conn.execute(
                """
                UPDATE leak_reports SET derrubada_status = ?,
                    derrubada_canal = ?, derrubada_atualizado_em = ?
                WHERE id = ?
                """,
                (novo_status, canal_final, agora, leak_id),
            )
        conn.execute(
            """
            INSERT INTO derrubada_evento
                (leak_id, status, canal, nota, ator_user_id, ator_label, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                leak_id,
                novo_status,
                (canal or "").strip().lower()[:40],
                (nota or "").strip()[:1000],
                ator_id,
                ator_label,
                agora,
            ),
        )
    return True


def registrar_nota_derrubada(leak_id, nota, *, ator=None, canal=""):
    ator_id, ator_label = _ator_de(ator)
    with conexao() as conn:
        linha = conn.execute(
            "SELECT derrubada_status FROM leak_reports WHERE id = ?", (leak_id,)
        ).fetchone()
        if linha is None:
            return None
        conn.execute(
            """
            INSERT INTO derrubada_evento
                (leak_id, status, canal, nota, ator_user_id, ator_label, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                leak_id,
                linha["derrubada_status"] or "pendente",
                (canal or "").strip().lower()[:40],
                (nota or "").strip()[:1000],
                ator_id,
                ator_label,
                _agora_utc(),
            ),
        )
    return True


PLANOS_PADRAO = {
    "gratis": {
        "nome": "Gratuito",
        "max_perfis": 5,
        "buscas_dia": 4,
        "frequencia_horas": 24,
        "preco_centavos": 0,
        "descricao": "Conta atual. Sem cobrança; os limites valem desde já.",
        "permite_remocao": 0,
        "limite_remocao": 0,
    },
    "pro": {
        "nome": "Pro (futuro)",
        "max_perfis": 20,
        "buscas_dia": 12,
        "frequencia_horas": 6,
        "preco_centavos": 0,
        "descricao": "Preparado para quando houver cobrança. Ainda não é vendido.",
        "permite_remocao": 1,
        "limite_remocao": 0,
    },
}

ACAO_AUDITORIA = {
    "login_falha": "Tentativa de login falhou",
    "login_bloqueado": "Login bloqueado por tentativas",
    "conta_excluida": "Conta e dados excluídos",
    "exportacao": "Exportação de dados",
    "verificacao": "Verificação de remoção",
    "dominio_status": "Domínio aprovado/rejeitado",
    "contato_abuso": "Contato de abuso alterado",
    "modelo_texto": "Modelo de texto alterado",
    "plano_alterado": "Limite de plano alterado",
    "perfil_criado": "Perfil monitorado criado",
    "agendamento_alterado": "Agendamento de busca alterado",
    "perfil_removido": "Perfil monitorado removido",
    "plataforma_perfil_ajustada": "Estratégias de plataforma de perfil alteradas",
    "usuario_excluido": "Usuário excluído pelo admin",
    "estrategia_criada": "Estratégia de busca criada",
    "estrategia_alterada": "Estratégia de busca alterada",
    "estrategia_excluida": "Estratégia de busca excluída",
    "estrategia_padrao": "Estratégia de busca padrão alterada",
    "estrategia_duplicada": "Estratégia de busca duplicada",
    "usuario_estrategia": "Estratégia de busca da conta alterada",
    "derrubada_status": "Status da fila de derrubada alterado",
    "derrubada_lote": "Fila de derrubada: envio em lote",
    "derrubada_nota": "Nota adicionada à fila de derrubada",
    "derrubada_bloqueada": "Ação da fila de derrubada bloqueada",
}


def _migrar_plano_usuario():
    """Plano da conta, para os limites por plano."""
    with conexao() as conn:
        if usando_postgresql():
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS plano TEXT NOT NULL DEFAULT 'gratis'"
            )
        else:
            existentes = {
                coluna["name"] for coluna in conn.execute("PRAGMA table_info(users)")
            }
            if "plano" not in existentes:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN plano TEXT NOT NULL DEFAULT 'gratis'"
                )


def _migrar_derrubadas():
    """Fila de derrubada: status e histórico por link confirmado, e flag de plano.

    `leak_reports` continua sendo o item (nenhuma tabela de vazados é duplicada).
    Entram só o estado da derrubada, o histórico com quem agiu e o canal, e nas
    planilhas de plano a permissão de remoção com cota opcional (0 = sem cota).
    """
    pk = (
        "BIGSERIAL PRIMARY KEY"
        if usando_postgresql()
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    leak = "BIGINT" if usando_postgresql() else "INTEGER"
    ator = "BIGINT" if usando_postgresql() else "INTEGER"
    with conexao() as conn:
        colunas_leak = _colunas_de_tabela(conn, "leak_reports")
        nova_coluna_status = "derrubada_status" not in colunas_leak
        _adicionar_colunas(
            conn,
            "leak_reports",
            {
                "derrubada_status": "TEXT NOT NULL DEFAULT 'pendente'",
                "derrubada_canal": "TEXT NOT NULL DEFAULT ''",
                "derrubada_atualizado_em": "TEXT",
            },
        )
        if nova_coluna_status:
            conn.execute(
                """
                UPDATE leak_reports SET derrubada_status = CASE
                    WHEN situacao = 'removido' THEN 'removido'
                    WHEN situacao = 'em_remocao' THEN 'em_andamento'
                    ELSE 'pendente' END
                """
            )
        colunas_plano = _colunas_de_tabela(conn, "plano_limite")
        nova_permissao = "permite_remocao" not in colunas_plano
        _adicionar_colunas(
            conn,
            "plano_limite",
            {
                "permite_remocao": "INTEGER NOT NULL DEFAULT 0",
                "limite_remocao": "INTEGER NOT NULL DEFAULT 0",
            },
        )
        if nova_permissao:
            # Plano gratuito (busca pessoal) não derruba; os pagos sim.
            conn.execute(
                "UPDATE plano_limite SET permite_remocao = CASE"
                " WHEN plano = 'gratis' THEN 0 ELSE 1 END"
            )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS derrubada_evento (
                id {pk},
                leak_id {leak} NOT NULL REFERENCES leak_reports(id) ON DELETE CASCADE,
                status TEXT NOT NULL DEFAULT '',
                canal TEXT NOT NULL DEFAULT '',
                nota TEXT NOT NULL DEFAULT '',
                ator_user_id {ator},
                ator_label TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS derrubada_evento_item"
            " ON derrubada_evento (leak_id, criado_em)"
        )


def _migrar_perfil_resolucao():
    """Registro das consultas de perfil (card P1).

    Guarda só metadados da consulta (plataforma, estratégia, estado, duração e
    motivo). Nome, bio ou imagem de terceiros não entram aqui.
    """
    pk = "BIGSERIAL PRIMARY KEY" if usando_postgresql() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    criadora = "BIGINT" if usando_postgresql() else "INTEGER"
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS perfil_resolucao (
                id {pk},
                criadora_id {criadora},
                plataforma TEXT NOT NULL DEFAULT '',
                arroba TEXT NOT NULL DEFAULT '',
                estrategia TEXT NOT NULL DEFAULT '',
                estado TEXT NOT NULL DEFAULT '',
                duracao_ms INTEGER NOT NULL DEFAULT 0,
                motivo TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS perfil_resolucao_criadora"
            " ON perfil_resolucao (criadora_id, criado_em)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS perfil_resolucao_plataforma"
            " ON perfil_resolucao (plataforma, estrategia, estado)"
        )


def _migrar_descoberta_contas():
    """Descoberta de contas pelo TinyFish Fetch e consumo por etapa do cadastro.

    `perfil_descoberta` guarda o resultado de cada site checado (site, URL,
    status, provedor que resolveu, data e consumo). `consumo_api` guarda o
    quanto cada etapa do cadastro gastou em SerpApi, TinyFish Search e
    TinyFish Fetch, para o painel de admin.
    """
    pk = (
        "BIGSERIAL PRIMARY KEY"
        if usando_postgresql()
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    criadora = (
        "BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE"
        if usando_postgresql()
        else "INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE"
    )
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS perfil_descoberta (
                id {pk},
                criadora_id {criadora},
                arroba_informado TEXT NOT NULL DEFAULT '',
                plataforma TEXT NOT NULL DEFAULT '',
                arroba TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT '',
                provedor TEXT NOT NULL DEFAULT '',
                nome TEXT NOT NULL DEFAULT '',
                link TEXT NOT NULL DEFAULT '',
                motivo TEXT NOT NULL DEFAULT '',
                consumo INTEGER NOT NULL DEFAULT 0,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS perfil_descoberta_criadora"
            " ON perfil_descoberta (criadora_id, criado_em)"
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS consumo_api (
                id {pk},
                criadora_id {criadora},
                etapa TEXT NOT NULL DEFAULT '',
                provedor TEXT NOT NULL DEFAULT '',
                quantidade INTEGER NOT NULL DEFAULT 0,
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS consumo_api_criadora"
            " ON consumo_api (criadora_id, criado_em)"
        )


def _criar_tabelas_fase_r():
    """Tabelas da Fase R (representacao) em bancos que ja existiam."""
    id_pk = "BIGSERIAL PRIMARY KEY" if usando_postgresql() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ref_operador = (
        "BIGINT REFERENCES users(id) ON DELETE SET NULL"
        if usando_postgresql()
        else "INTEGER REFERENCES users(id) ON DELETE SET NULL"
    )
    ref_criadora = (
        "BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE"
        if usando_postgresql()
        else "INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE"
    )
    comandos = (
        f"""
        CREATE TABLE IF NOT EXISTS atribuicao (
            id {id_pk},
            operador_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            criadora_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (operador_id, criadora_id)
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS autorizacao (
            id {id_pk},
            criadora_id {ref_criadora},
            escopo TEXT NOT NULL DEFAULT '[]',
            perfis TEXT NOT NULL DEFAULT '[]',
            modos TEXT NOT NULL DEFAULT '{{}}',
            inicio TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            fim TEXT,
            status TEXT NOT NULL DEFAULT 'pendente',
            contrato_versao TEXT NOT NULL DEFAULT '',
            contrato_referencia TEXT NOT NULL DEFAULT '',
            contrato_arquivo TEXT NOT NULL DEFAULT '',
            contrato_nome TEXT NOT NULL DEFAULT '',
            contrato_anexado_em TEXT,
            exportado_em TEXT,
            contrato_excluido_em TEXT,
            assinada_em TEXT,
            metodo_assinatura TEXT NOT NULL DEFAULT '',
            revogada_em TEXT,
            motivo TEXT NOT NULL DEFAULT '',
            criado_por {ref_operador},
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS autorizacao_criadora"
        " ON autorizacao (criadora_id, status)",
        f"""
        CREATE TABLE IF NOT EXISTS autorizacao_evento (
            id {id_pk},
            autorizacao_id BIGINT NOT NULL REFERENCES autorizacao(id) ON DELETE CASCADE,
            criadora_id BIGINT NOT NULL,
            ator_id BIGINT,
            ator_label TEXT NOT NULL DEFAULT '',
            em_nome_de BIGINT,
            tipo TEXT NOT NULL,
            detalhe TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS autorizacao_evento_autorizacao"
        " ON autorizacao_evento (autorizacao_id, criado_em)",
        f"""
        CREATE TABLE IF NOT EXISTS pedido_acao (
            id {id_pk},
            criadora_id {ref_criadora},
            criado_por {ref_operador},
            origem TEXT NOT NULL DEFAULT 'criadora',
            alvo_tipo TEXT NOT NULL DEFAULT '',
            alvo_id TEXT NOT NULL DEFAULT '',
            descricao TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'aberto',
            resposta TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS pedido_acao_criadora"
        " ON pedido_acao (criadora_id, status)",
        f"""
        CREATE TABLE IF NOT EXISTS notificacao_operador (
            id {id_pk},
            operador_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            criadora_id BIGINT,
            tipo TEXT NOT NULL,
            mensagem TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            lido_em TEXT
        )
        """,
        "CREATE INDEX IF NOT EXISTS notificacao_operador_pendente"
        " ON notificacao_operador (operador_id, lido_em)",
    )
    with conexao() as conn:
        for comando in comandos:
            conn.execute(comando)


def _migrar_fase_r():
    """Colunas novas da Fase R e a trilha de auditoria append-only."""
    colunas = {
        "perfil_monitorado": (
            ("conferido_em", "TEXT"),
            ("conferido_por", "TEXT NOT NULL DEFAULT ''"),
            ("conferido_como", "TEXT NOT NULL DEFAULT ''"),
            ("confirmado_pela_criadora_em", "TEXT"),
            ("proximo_lembrete_em", "TEXT"),
            ("confirmado_como", "TEXT NOT NULL DEFAULT ''"),
            ("confirmacao_resumo", "TEXT NOT NULL DEFAULT ''"),
        ),
        "acao_remocao": (
            ("autorizacao_id", "INTEGER"),
            ("autorizacao_versao", "TEXT NOT NULL DEFAULT ''"),
            ("em_nome_de", "INTEGER"),
            ("aprovacao_status", "TEXT NOT NULL DEFAULT ''"),
            ("aprovacao_modo", "TEXT NOT NULL DEFAULT ''"),
            ("aprovado_por", "INTEGER"),
            ("aprovado_em", "TEXT"),
            ("enviado_por", "INTEGER"),
        ),
        "auditoria_evento": (
            ("em_nome_de", "INTEGER"),
            ("autorizacao_id", "INTEGER"),
            ("autorizacao_versao", "TEXT NOT NULL DEFAULT ''"),
            ("camada", "TEXT NOT NULL DEFAULT ''"),
            ("canal", "TEXT NOT NULL DEFAULT ''"),
            ("resultado", "TEXT NOT NULL DEFAULT ''"),
        ),
    }
    with conexao() as conn:
        for tabela, definicoes in colunas.items():
            if usando_postgresql():
                for nome, tipo in definicoes:
                    conn.execute(
                        f"ALTER TABLE {tabela} ADD COLUMN IF NOT EXISTS {nome} {tipo}"
                    )
                continue
            existentes = {
                coluna["name"]
                for coluna in conn.execute(f"PRAGMA table_info({tabela})")
            }
            if not existentes:
                continue
            for nome, tipo in definicoes:
                if nome not in existentes:
                    conn.execute(f"ALTER TABLE {tabela} ADD COLUMN {nome} {tipo}")
    _criar_triggers_auditoria()


def _criar_triggers_auditoria():
    """A trilha e append-only: nada de UPDATE de conteudo nem DELETE.

    A unica alteracao aceita e a anonimizacao de `actor_user_id` (LGPD, D52),
    feita quando a conta e excluida; o restante do evento fica intacto.
    """
    with conexao() as conn:
        if usando_postgresql():
            conn.execute(
                """
                CREATE OR REPLACE FUNCTION auditoria_evento_append_only()
                RETURNS trigger AS $$
                BEGIN
                    RAISE EXCEPTION 'auditoria_evento e append-only';
                END;
                $$ LANGUAGE plpgsql
                """
            )
            for evento in ("UPDATE", "DELETE"):
                conn.execute(
                    f"DROP TRIGGER IF EXISTS auditoria_evento_sem_{evento.lower()} "
                    "ON auditoria_evento"
                )
            conn.execute(
                """
                CREATE TRIGGER auditoria_evento_sem_update
                BEFORE UPDATE ON auditoria_evento
                FOR EACH ROW
                WHEN (OLD.actor_user_id IS NULL OR NEW.actor_user_id IS NOT NULL)
                EXECUTE FUNCTION auditoria_evento_append_only()
                """
            )
            conn.execute(
                """
                CREATE TRIGGER auditoria_evento_sem_delete
                BEFORE DELETE ON auditoria_evento
                FOR EACH ROW
                EXECUTE FUNCTION auditoria_evento_append_only()
                """
            )
            return
        conn.execute("DROP TRIGGER IF EXISTS auditoria_evento_sem_update")
        conn.execute(
            """
            CREATE TRIGGER auditoria_evento_sem_update
            BEFORE UPDATE ON auditoria_evento
            FOR EACH ROW
            WHEN (OLD.actor_user_id IS NULL OR NEW.actor_user_id IS NOT NULL)
            BEGIN
                SELECT RAISE(ABORT, 'auditoria_evento e append-only');
            END
            """
        )
        conn.execute("DROP TRIGGER IF EXISTS auditoria_evento_sem_delete")
        conn.execute(
            """
            CREATE TRIGGER auditoria_evento_sem_delete
            BEFORE DELETE ON auditoria_evento
            BEGIN
                SELECT RAISE(ABORT, 'auditoria_evento e append-only');
            END
            """
        )


def _migrar_escada_declaracao():
    """Declaracao de titularidade da Fase 5C em bancos que ja existiam."""
    colunas = (
        ("declaracao_em", "TEXT"),
        ("declaracao_usuario", "TEXT NOT NULL DEFAULT ''"),
    )
    with conexao() as conn:
        if usando_postgresql():
            for nome, tipo in colunas:
                conn.execute(
                    f"ALTER TABLE acao_remocao ADD COLUMN IF NOT EXISTS {nome} {tipo}"
                )
            return
        existentes = {
            coluna["name"]
            for coluna in conn.execute("PRAGMA table_info(acao_remocao)")
        }
        if not existentes:
            return
        for nome, tipo in colunas:
            if nome not in existentes:
                conn.execute(f"ALTER TABLE acao_remocao ADD COLUMN {nome} {tipo}")


def _migrar_avisos_resultado():
    """Preferências de “saiu do ar” e “voltou” em bancos que já existiam."""
    with conexao() as conn:
        _adicionar_colunas(
            conn,
            "preferencia_aviso",
            {
                "email_removido": "INTEGER NOT NULL DEFAULT 1",
                "email_retorno": "INTEGER NOT NULL DEFAULT 1",
            },
        )


def _semear_planos():
    agora = _agora_utc()
    with conexao() as conn:
        for plano, dados in PLANOS_PADRAO.items():
            conn.execute(
                """
                INSERT INTO plano_limite
                    (plano, nome, max_perfis, buscas_dia, frequencia_horas,
                     preco_centavos, descricao, permite_remocao,
                     limite_remocao, atualizado_em)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (plano) DO NOTHING
                """,
                (
                    plano,
                    dados["nome"],
                    dados["max_perfis"],
                    dados["buscas_dia"],
                    dados["frequencia_horas"],
                    dados["preco_centavos"],
                    dados["descricao"],
                    int(dados.get("permite_remocao") or 0),
                    max(0, int(dados.get("limite_remocao") or 0)),
                    agora,
                ),
            )


def listar_planos():
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT plano, nome, max_perfis, buscas_dia, frequencia_horas,"
                " preco_centavos, descricao, permite_remocao, limite_remocao,"
                " atualizado_em FROM plano_limite"
                " ORDER BY preco_centavos, plano"
            ).fetchall()
        ]


def obter_plano(plano):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT plano, nome, max_perfis, buscas_dia, frequencia_horas,"
            " preco_centavos, descricao, permite_remocao, limite_remocao"
            " FROM plano_limite WHERE plano = ?",
            ((plano or "gratis").strip().lower(),),
        ).fetchone()
    return dict(linha) if linha else None


def salvar_plano(
    plano,
    nome,
    max_perfis,
    buscas_dia,
    frequencia_horas,
    descricao="",
    permite_remocao=0,
    limite_remocao=0,
):
    plano = (plano or "").strip().lower()
    if not plano or not re.fullmatch(r"[a-z0-9_-]{2,32}", plano):
        raise ValueError("Código de plano inválido.")
    if not (nome or "").strip():
        raise ValueError("Informe o nome do plano.")
    valores = {
        "max_perfis": max(1, int(max_perfis)),
        "buscas_dia": max(1, int(buscas_dia)),
        "frequencia_horas": max(1, int(frequencia_horas)),
        "permite_remocao": 1 if str(permite_remocao).strip().lower() in {"1", "true", "sim", "on", "yes"} else 0,
        "limite_remocao": max(0, int(limite_remocao or 0)),
    }
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO plano_limite
                (plano, nome, max_perfis, buscas_dia, frequencia_horas,
                 preco_centavos, descricao, permite_remocao, limite_remocao,
                 atualizado_em)
            VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
            ON CONFLICT (plano) DO UPDATE SET
                nome = excluded.nome,
                max_perfis = excluded.max_perfis,
                buscas_dia = excluded.buscas_dia,
                frequencia_horas = excluded.frequencia_horas,
                descricao = excluded.descricao,
                permite_remocao = excluded.permite_remocao,
                limite_remocao = excluded.limite_remocao,
                atualizado_em = excluded.atualizado_em
            """,
            (
                plano,
                nome.strip()[:80],
                valores["max_perfis"],
                valores["buscas_dia"],
                valores["frequencia_horas"],
                (descricao or "").strip()[:500],
                valores["permite_remocao"],
                valores["limite_remocao"],
                _agora_utc(),
            ),
        )


def contar_dados_conta(user_id):
    """O que a exclusao vai apagar, para a pessoa ver antes de confirmar."""
    with conexao() as conn:
        def total(tabela, coluna):
            linha = conn.execute(
                f"SELECT COUNT(*) AS total FROM {tabela} WHERE {coluna} = ?",
                (user_id,),
            ).fetchone()
            return int((linha["total"] if linha else 0) or 0)

        return {
            "candidatos": total("search_candidates", "user_id"),
            "perfis": total("perfil_monitorado", "criadora_id"),
            "variantes": total("nome_variante", "criadora_id"),
            "execucoes": total("busca_execucao", "criadora_id"),
            "pedidos": total("pedido_remocao", "user_id"),
            "fotos": total("user_search_photos", "user_id"),
        }


def atualizar_plano_usuario(user_id, plano):
    plano = (plano or "gratis").strip().lower()
    with conexao() as conn:
        if not conn.execute(
            "SELECT plano FROM plano_limite WHERE plano = ?", (plano,)
        ).fetchone():
            raise ValueError("Plano inexistente.")
        cur = conn.execute(
            "UPDATE users SET plano = ? WHERE id = ?", (plano, user_id)
        )
        return cur.rowcount > 0


def plano_do_usuario(user_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT u.plano FROM users u WHERE u.id = ?", (user_id,)
        ).fetchone()
    return (linha["plano"] if linha and linha["plano"] else "gratis")


def _limites_do_usuario(user_id):
    plano = obter_plano(plano_do_usuario(user_id)) or obter_plano("gratis") or {}
    return {
        "max_perfis": int(plano.get("max_perfis") or LIMITE_PERFIS_PADRAO),
        "buscas_dia": int(plano.get("buscas_dia") or LIMITE_BUSCAS_DIA_PADRAO),
        "frequencia_horas": int(plano.get("frequencia_horas") or 24),
    }


# --- Auditoria ---------------------------------------------------------------


def registrar_auditoria(
    acao,
    actor=None,
    alvo_tipo="",
    alvo_id="",
    detalhe="",
    ip="",
    *,
    em_nome_de=None,
    autorizacao_id=None,
    autorizacao_versao="",
    camada="",
    canal="",
    resultado="",
):
    """Trilha de acoes sensiveis, append-only. Nunca recebe senha, token,
    trecho do site ou conteudo explicito.

    Toda acao feita em nome da criadora grava o ator (operador), em nome de
    quem, a autorizacao e a versao do contrato, alem da camada, do canal e do
    resultado.
    """
    dados_actor = dict(actor) if actor else {}
    actor_user_id = dados_actor.get("id")
    actor_label = ""
    if dados_actor:
        actor_label = (
            dados_actor.get("username") or dados_actor.get("public_name") or ""
        )[:80]
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO auditoria_evento
                (actor_user_id, actor_label, acao, alvo_tipo, alvo_id,
                 detalhe, ip, em_nome_de, autorizacao_id, autorizacao_versao,
                 camada, canal, resultado, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                actor_user_id,
                actor_label,
                (acao or "")[:60],
                (alvo_tipo or "")[:40],
                str(alvo_id or "")[:120],
                (detalhe or "")[:1000],
                (ip or "")[:64],
                em_nome_de or None,
                autorizacao_id or None,
                (autorizacao_versao or "")[:60],
                (camada or "")[:40],
                (canal or "")[:40],
                (resultado or "")[:60],
                _agora_utc(),
            ),
        )


def listar_auditoria(limite=100, acao=""):
    sql = (
        "SELECT id, actor_user_id, actor_label, acao, alvo_tipo, alvo_id,"
        " detalhe, ip, em_nome_de, autorizacao_id, autorizacao_versao,"
        " camada, canal, resultado, criado_em FROM auditoria_evento"
    )
    parametros = []
    if acao:
        sql += " WHERE acao = ?"
        parametros.append(acao)
    sql += " ORDER BY id DESC LIMIT ?"
    parametros.append(max(1, int(limite)))
    with conexao() as conn:
        return [dict(linha) for linha in conn.execute(sql, parametros).fetchall()]


def dias_retencao_auditoria() -> int:
    try:
        return max(1, int(os.getenv("RETENCAO_AUDITORIA_DIAS", "365")))
    except ValueError:
        return 365


def purgar_auditoria(dias=None):
    """Limpa apenas tentativas de login antigas.

    A trilha de auditoria e append-only (Fase R): nao existe UPDATE nem DELETE
    em `auditoria_evento`, nem para “purgar”. A retencao de 12 meses vale para
    o contrato assinado, nao para a trilha. A funcao continua existindo para
    nao quebrar a rotina de boot e devolve 0.
    """
    prazo = dias or dias_retencao_auditoria()
    corte = (datetime.now(timezone.utc) - timedelta(days=prazo)).isoformat()
    with conexao() as conn:
        conn.execute("DELETE FROM login_tentativa WHERE criado_em < ?", (corte,))
    return 0


def _anonimizar_auditoria_usuario(conn, user_id):
    """Anonimizacao minima aceita pela trilha (LGPD, D52).

    Só o vínculo do ator com a conta cai; a ação, a data e o alvo continuam na
    trilha. O gatilho de append-only permite exatamente esta alteração.
    """
    conn.execute(
        """
        UPDATE auditoria_evento
           SET actor_user_id = NULL, actor_label = ''
         WHERE actor_user_id = ?
        """,
        (user_id,),
    )


# --- Login: limite de tentativas --------------------------------------------

MAX_TENTATIVAS_LOGIN = 5
JANELA_TENTATIVAS_MINUTOS = 15


def registrar_tentativa_login(username, ip=""):
    with conexao() as conn:
        conn.execute(
            "INSERT INTO login_tentativa (username, ip, criado_em) VALUES (?, ?, ?)",
            ((username or "").strip()[:190].lower(), (ip or "")[:64], _agora_utc()),
        )


def limpar_tentativas_login(username, ip=""):
    """Limpa só as falhas deste usuário; não apaga as de outra pessoa no mesmo IP."""
    with conexao() as conn:
        conn.execute(
            "DELETE FROM login_tentativa WHERE lower(username) = lower(?)",
            ((username or "").strip(),),
        )


def tentativas_login_recentes(username, ip="", janela_minutos=JANELA_TENTATIVAS_MINUTOS):
    corte = (
        datetime.now(timezone.utc) - timedelta(minutes=janela_minutos)
    ).isoformat()
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT
                SUM(CASE WHEN lower(username) = lower(?) THEN 1 ELSE 0 END) AS por_usuario,
                SUM(CASE WHEN ip != '' AND ip = ? THEN 1 ELSE 0 END) AS por_ip
            FROM login_tentativa WHERE criado_em >= ?
            """,
            ((username or "").strip(), (ip or "").strip(), corte),
        ).fetchone()
    return {
        "por_usuario": int((linha["por_usuario"] if linha else 0) or 0),
        "por_ip": int((linha["por_ip"] if linha else 0) or 0),
    }


# --- Uso e custo -------------------------------------------------------------


def uso_buscas(dias=7):
    """Buscas por criadora e por dia, falhas por tipo e limite do plano."""
    dias = max(1, min(90, int(dias)))
    hoje = datetime.now(timezone.utc).date()
    inicio = (hoje - timedelta(days=dias - 1)).isoformat()
    datas = [(hoje - timedelta(days=indice)).isoformat() for indice in range(dias - 1, -1, -1)]
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT e.criadora_id, u.username, u.public_name, u.plano, e.status,
                   e.motivo_falha, e.criada_em
            FROM busca_execucao e JOIN users u ON u.id = e.criadora_id
            WHERE e.criada_em >= ?
            ORDER BY e.criada_em
            """,
            (inicio,),
        ).fetchall()
    criadoras = {}
    totais_dia = {data: 0 for data in datas}
    falhas_tipo = {}
    for linha in linhas:
        data = str(linha["criada_em"] or "")[:10]
        if data not in totais_dia:
            continue
        chave = linha["criadora_id"]
        registro = criadoras.setdefault(
            chave,
            {
                "criadora_id": chave,
                "nome": linha["public_name"] or linha["username"],
                "plano": linha["plano"] or "gratis",
                "por_dia": {dia: 0 for dia in datas},
                "total": 0,
                "falhas": 0,
                "hoje": 0,
            },
        )
        registro["por_dia"][data] += 1
        registro["total"] += 1
        if data == hoje.isoformat():
            registro["hoje"] += 1
        totais_dia[data] += 1
        if linha["status"] in {"erro", "avisos"}:
            registro["falhas"] += 1
            tipo = (linha["motivo_falha"] or "sem_motivo").strip() or "sem_motivo"
            falhas_tipo[tipo] = falhas_tipo.get(tipo, 0) + 1
    limites = {}
    for chave, registro in criadoras.items():
        limites = _limites_do_usuario(chave)
        registro["limite_dia"] = limites["buscas_dia"]
    return {
        "dias": datas,
        "criadoras": sorted(
            criadoras.values(), key=lambda item: (-item["total"], item["nome"])
        ),
        "total_por_dia": totais_dia,
        "total": len(linhas),
        "falhas_por_tipo": sorted(
            ({"tipo": tipo, "total": total} for tipo, total in falhas_tipo.items()),
            key=lambda item: -item["total"],
        ),
    }


# --- Sinais de abuso (somente alerta) ---------------------------------------


def sinais_abuso():
    """Alertas para o admin; nada aqui bloqueia conta automaticamente."""
    agora = datetime.now(timezone.utc)
    corte_24h = (agora - timedelta(hours=24)).isoformat()
    corte_7d = (agora - timedelta(days=7)).isoformat()
    sinais = []
    with conexao() as conn:
        for linha in conn.execute(
            """
            SELECT lower(username) AS username, COUNT(*) AS total
            FROM login_tentativa WHERE criado_em >= ? AND username != ''
            GROUP BY lower(username) HAVING COUNT(*) >= ?
            ORDER BY total DESC LIMIT 10
            """,
            (corte_24h, MAX_TENTATIVAS_LOGIN),
        ).fetchall():
            sinais.append(
                {
                    "tipo": "login",
                    "titulo": f"{linha['total']} falhas de login para {linha['username']}",
                    "detalhe": "Confira se é a própria pessoa errando a senha ou tentativa de acesso.",
                }
            )
        for linha in conn.execute(
            """
            SELECT e.criadora_id, u.username, u.public_name, COUNT(*) AS total
            FROM busca_execucao e JOIN users u ON u.id = e.criadora_id
            WHERE e.criada_em >= ? AND e.status = 'erro'
            GROUP BY e.criadora_id, u.username, u.public_name
            HAVING COUNT(*) >= 3 ORDER BY total DESC LIMIT 10
            """,
            (corte_24h,),
        ).fetchall():
            sinais.append(
                {
                    "tipo": "falhas_busca",
                    "titulo": f"{linha['total']} buscas falharam em 24 h para "
                    f"{linha['public_name'] or linha['username']}",
                    "detalhe": "Pode ser chave sem saldo, bloqueio do provedor ou configuração.",
                }
            )
        for linha in conn.execute(
            """
            SELECT p.user_id, u.username, u.public_name, COUNT(*) AS total
            FROM pedido_remocao p JOIN users u ON u.id = p.user_id
            WHERE p.checagem_resultado = 'erro' AND p.checagem_em >= ?
            GROUP BY p.user_id, u.username, u.public_name
            HAVING COUNT(*) >= 3 ORDER BY total DESC LIMIT 10
            """,
            (corte_24h,),
        ).fetchall():
            sinais.append(
                {
                    "tipo": "verificacoes",
                    "titulo": f"{linha['total']} verificações falharam em 24 h para "
                    f"{linha['public_name'] or linha['username']}",
                    "detalhe": "Pode ser bloqueio do buscador ou links inválidos; confira antes de agir.",
                }
            )
        for linha in conn.execute(
            """
            SELECT actor_label, COUNT(*) AS total,
                   SUM(CASE WHEN acao = 'perfil_removido' THEN 1 ELSE 0 END) AS remocoes
            FROM auditoria_evento
            WHERE criado_em >= ? AND acao IN ('perfil_criado', 'perfil_removido')
            GROUP BY actor_label
            HAVING COUNT(*) >= 3 AND SUM(CASE WHEN acao = 'perfil_removido' THEN 1 ELSE 0 END) >= 2
            ORDER BY total DESC LIMIT 10
            """,
            (corte_7d,),
        ).fetchall():
            sinais.append(
                {
                    "tipo": "perfis",
                    "titulo": f"Perfis criados e removidos em sequência por {linha['actor_label'] or 'conta'}",
                    "detalhe": f"{linha['total']} eventos, {linha['remocoes']} remoções em 7 dias.",
                }
            )
        for linha in conn.execute(
            """
            SELECT e.criadora_id, u.username, u.public_name, u.plano, COUNT(*) AS total
            FROM busca_execucao e JOIN users u ON u.id = e.criadora_id
            WHERE e.criada_em >= ?
            GROUP BY e.criadora_id, u.username, u.public_name, u.plano
            ORDER BY total DESC LIMIT 20
            """,
            (corte_24h,),
        ).fetchall():
            limite = _limites_do_usuario(linha["criadora_id"])["buscas_dia"]
            if linha["total"] > limite * 2:
                sinais.append(
                    {
                        "tipo": "volume",
                        "titulo": f"Volume anormal: {linha['total']} buscas em 24 h para "
                        f"{linha['public_name'] or linha['username']}",
                        "detalhe": f"O plano {linha['plano']} permite {limite} por dia.",
                    }
                )
        for linha in conn.execute(
            """
            SELECT actor_label, COUNT(*) AS total FROM auditoria_evento
            WHERE criado_em >= ? AND acao = 'conta_excluida'
            GROUP BY actor_label HAVING COUNT(*) >= 3 ORDER BY total DESC LIMIT 5
            """,
            (corte_24h,),
        ).fetchall():
            sinais.append(
                {
                    "tipo": "exclusoes",
                    "titulo": f"{linha['total']} contas excluídas em 24 h",
                    "detalhe": "Confirme se foram pedidos legítimos das titulares.",
                }
            )
    return sinais


# --- Modelos de texto editáveis ---------------------------------------------


def obter_modelo_texto(codigo):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT codigo, titulo, conteudo, atualizado_em FROM modelo_texto"
            " WHERE codigo = ?",
            ((codigo or "").strip(),),
        ).fetchone()
    return dict(linha) if linha else None


def salvar_modelo_texto(codigo, titulo, conteudo):
    codigo = (codigo or "").strip()
    if not re.fullmatch(r"[a-z]{2,8}", codigo):
        raise ValueError("Código de modelo inválido.")
    if not (conteudo or "").strip():
        raise ValueError("O modelo não pode ficar vazio.")
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO modelo_texto (codigo, titulo, conteudo, atualizado_em)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (codigo) DO UPDATE SET
                titulo = excluded.titulo,
                conteudo = excluded.conteudo,
                atualizado_em = excluded.atualizado_em
            """,
            (codigo, (titulo or "").strip()[:80], conteudo[:20000], _agora_utc()),
        )


def restaurar_modelo_texto(codigo):
    with conexao() as conn:
        conn.execute("DELETE FROM modelo_texto WHERE codigo = ?", ((codigo or ""),))


def registrar_checagem_pedido(
    user_id, pedido_id, resultado, detalhes, proxima_checagem_em, resumo
):
    """Guarda o resultado da checagem; nunca muda o status sozinho."""
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE pedido_remocao SET checagem_em = ?, checagem_resultado = ?,
                checagem_json = ?, proxima_checagem_em = ?,
                sugestao_removido = ?
            WHERE user_id = ? AND id = ?
            """,
            (
                _agora_utc(),
                resultado,
                json.dumps(detalhes, ensure_ascii=False, default=str),
                proxima_checagem_em,
                1 if resultado == "ausente" else 0,
                user_id,
                pedido_id,
            ),
        )
        if cur.rowcount:
            conn.execute(
                "INSERT INTO pedido_remocao_evento (pedido_id, status, nota)"
                " VALUES (?, 'checagem', ?)",
                (pedido_id, resumo),
            )
        return cur.rowcount > 0


# --- Avisos, linha do tempo e indicadores -----------------------------------


def obter_preferencia_aviso(user_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT user_id, email_scan, resumo_diario, resumo_semanal,
                   email_removido, email_retorno,
                   ultimo_resumo_diario, ultimo_resumo_semanal, atualizado_em
            FROM preferencia_aviso WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
    if linha is None:
        return {
            "user_id": user_id,
            "email_scan": 1,
            "resumo_diario": 0,
            "resumo_semanal": 0,
            "email_removido": 1,
            "email_retorno": 1,
            "ultimo_resumo_diario": None,
            "ultimo_resumo_semanal": None,
        }
    return dict(linha)


def salvar_preferencia_aviso(
    user_id,
    email_scan,
    resumo_diario,
    resumo_semanal,
    email_removido=True,
    email_retorno=True,
):
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO preferencia_aviso
                (user_id, email_scan, resumo_diario, resumo_semanal,
                 email_removido, email_retorno, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (user_id) DO UPDATE SET
                email_scan = excluded.email_scan,
                resumo_diario = excluded.resumo_diario,
                resumo_semanal = excluded.resumo_semanal,
                email_removido = excluded.email_removido,
                email_retorno = excluded.email_retorno,
                atualizado_em = excluded.atualizado_em
            """,
            (
                user_id,
                1 if email_scan else 0,
                1 if resumo_diario else 0,
                1 if resumo_semanal else 0,
                1 if email_removido else 0,
                1 if email_retorno else 0,
                _agora_utc(),
            ),
        )


def registrar_resumo_enviado(user_id, tipo, quando):
    coluna = "ultimo_resumo_diario" if tipo == "resumo_diario" else "ultimo_resumo_semanal"
    with conexao() as conn:
        cur = conn.execute(
            f"UPDATE preferencia_aviso SET {coluna} = ? WHERE user_id = ?",
            (quando, user_id),
        )
        if cur.rowcount == 0:
            conn.execute(
                "INSERT INTO preferencia_aviso (user_id) VALUES (?)", (user_id,)
            )
            conn.execute(
                f"UPDATE preferencia_aviso SET {coluna} = ? WHERE user_id = ?",
                (quando, user_id),
            )
        return True


def criar_aviso(user_id, tipo, chave, assunto, corpo_texto, corpo_html):
    """Grava o aviso na caixa de saida; `chave` evita envio duplicado."""
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO aviso_email
                (user_id, tipo, chave, assunto, corpo_texto, corpo_html)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (chave) DO NOTHING
            RETURNING id
            """,
            (user_id, tipo, chave, assunto, corpo_texto, corpo_html),
        )
        linha = cur.fetchone()
    return linha["id"] if linha else None


def listar_avisos_pendentes(limite=20):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT a.id, a.user_id, a.tipo, a.chave, a.assunto, a.corpo_texto,
                   a.corpo_html, a.criado_em, u.email, u.email_verified
            FROM aviso_email a JOIN users u ON u.id = a.user_id
            WHERE a.enviado_em IS NULL AND a.erro = ''
            ORDER BY a.id
            LIMIT ?
            """,
            (int(limite),),
        ).fetchall()


def marcar_aviso_enviado(aviso_id):
    with conexao() as conn:
        conn.execute(
            "UPDATE aviso_email SET enviado_em = ?, erro = '' WHERE id = ?",
            (_agora_utc(), aviso_id),
        )


def marcar_aviso_erro(aviso_id, erro):
    with conexao() as conn:
        conn.execute(
            "UPDATE aviso_email SET erro = ? WHERE id = ?",
            ((erro or "")[:1000], aviso_id),
        )


def listar_avisos_usuario(user_id, limite=12):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT id, tipo, assunto, criado_em, enviado_em, erro
            FROM aviso_email WHERE user_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (user_id, int(limite)),
        ).fetchall()


def candidatos_novos_da_execucao(execucao_id, limiar):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT url, dominio, title, nota, created_at
            FROM search_candidates
            WHERE execucao_id = ? AND COALESCE(nota, 0) >= ?
            ORDER BY nota DESC, id
            """,
            (execucao_id, int(limiar)),
        ).fetchall()


def contar_novos_desde(user_id, desde_iso, limiar):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT COUNT(*) AS total FROM search_candidates
            WHERE user_id = ? AND COALESCE(nota, 0) >= ?
              AND created_at >= ?
            """,
            (user_id, int(limiar), desde_iso),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def top_candidatos_desde(user_id, desde_iso, limiar, limite=3):
    with conexao() as conn:
        return conn.execute(
            """
            SELECT dominio, title, nota FROM search_candidates
            WHERE user_id = ? AND COALESCE(nota, 0) >= ?
              AND created_at >= ?
            ORDER BY nota DESC, id
            LIMIT ?
            """,
            (user_id, int(limiar), desde_iso, int(limite)),
        ).fetchall()


def _pedido_por_url(user_id):
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT pi.url, p.id, p.status, p.criado_em, p.enviado_em,
                   p.removido_em
            FROM pedido_remocao_item pi
            JOIN pedido_remocao p ON p.id = pi.pedido_id
            WHERE p.user_id = ?
            ORDER BY p.id
            """,
            (user_id,),
        ).fetchall()
    por_url = {}
    for linha in linhas:
        por_url[linha["url"]] = dict(linha)
    return por_url


def dados_linha_do_tempo(user_id):
    """Um registro por link, juntando deteccao, revisao e pedido de remocao."""
    with conexao() as conn:
        candidatos = conn.execute(
            """
            SELECT url, dominio, title, status, created_at, primeira_vez_em,
                   reviewed_at
            FROM search_candidates WHERE user_id = ?
            """,
            (user_id,),
        ).fetchall()
    linhas = {}
    for candidato in candidatos:
        linhas[candidato["url"]] = {
            "url": candidato["url"],
            "dominio": candidato["dominio"],
            "titulo": candidato["title"],
            "status_revisao": candidato["status"],
            "detectado_em": candidato["primeira_vez_em"] or candidato["created_at"],
            "revisado_em": candidato["reviewed_at"],
            "confirmado_em": None,
            "situacao": "",
            "pedido_id": None,
            "pedido_status": "",
            "enviado_em": None,
            "removido_em": None,
            "pedido_criado_em": None,
        }
    for leak in _leaks_da_criadora(user_id):
        registro = linhas.setdefault(
            leak["url"],
            {
                "url": leak["url"],
                "dominio": leak["dominio"],
                "titulo": leak["title"],
                "status_revisao": "leaked",
                "detectado_em": leak["created_at"],
                "revisado_em": leak["created_at"],
                "confirmado_em": None,
                "situacao": "",
                "pedido_id": None,
                "pedido_status": "",
                "enviado_em": None,
                "removido_em": None,
                "pedido_criado_em": None,
            },
        )
        registro["confirmado_em"] = leak["created_at"]
        registro["situacao"] = leak["situacao"]
    for url, pedido in _pedido_por_url(user_id).items():
        registro = linhas.get(url)
        if registro is None:
            continue
        registro["pedido_id"] = pedido["id"]
        registro["pedido_status"] = pedido["status"]
        registro["pedido_criado_em"] = pedido["criado_em"]
        registro["enviado_em"] = pedido["enviado_em"]
        registro["removido_em"] = pedido["removido_em"]
    return sorted(
        linhas.values(),
        key=lambda item: item["revisado_em"]
        or item["enviado_em"]
        or item["detectado_em"]
        or "",
        reverse=True,
    )


def _dias_entre(inicio, fim):
    try:
        a = datetime.fromisoformat(str(inicio))
        b = datetime.fromisoformat(str(fim))
    except (TypeError, ValueError):
        return None
    if a.tzinfo is None:
        a = a.replace(tzinfo=timezone.utc)
    if b.tzinfo is None:
        b = b.replace(tzinfo=timezone.utc)
    return max(0.0, (b - a).total_seconds() / 86400)


def indicadores_remocao(user_id):
    linhas = dados_linha_do_tempo(user_id)
    confirmados = [item for item in linhas if item["confirmado_em"]]
    removidos = [
        item
        for item in confirmados
        if item["situacao"] == "removido" or item["pedido_status"] == "removido"
    ]
    contagem = {}
    for item in confirmados:
        contagem[item["dominio"]] = contagem.get(item["dominio"], 0) + 1
    reincidentes = sorted(
        ({"dominio": dominio, "links": total} for dominio, total in contagem.items() if total >= 2),
        key=lambda item: (-item["links"], item["dominio"]),
    )
    tempos = [
        _dias_entre(item["pedido_criado_em"], item["removido_em"])
        for item in removidos
        if item["pedido_criado_em"] and item["removido_em"]
    ]
    tempos = [tempo for tempo in tempos if tempo is not None]
    return {
        "total_links": len(linhas),
        "confirmados": len(confirmados),
        "removidos": len(removidos),
        "taxa_remocao": (len(removidos) / len(confirmados)) if confirmados else 0.0,
        "reincidentes": reincidentes,
        "tempo_medio_dias": (sum(tempos) / len(tempos)) if tempos else None,
        "pedidos": len(listar_pedidos_remocao(user_id)),
    }


# --- Escada de escalonamento (Fase 5C) -------------------------------------


def criar_acao_remocao(
    criadora_id,
    pedido_id,
    dominio,
    camada,
    degrau,
    *,
    url="",
    destino="",
    canal="formulario",
    texto="",
    prazo_dias=4,
    contato_id=None,
    proximo_passo_em="",
    anotacoes="",
):
    """Cria um degrau da escada. Devolve None quando ele ja existe."""
    agora = _agora_utc()
    with conexao() as conn:
        existente = conn.execute(
            "SELECT id FROM acao_remocao WHERE pedido_id = ? AND degrau = ? AND url = ?",
            (pedido_id, degrau, url or ""),
        ).fetchone()
        if existente:
            return None
        cur = conn.execute(
            """
            INSERT INTO acao_remocao (
                criadora_id, pedido_id, dominio, url, camada, degrau, contato_id,
                destino, canal, status, texto, anotacoes, prazo_dias,
                proximo_passo_em, criado_em, atualizado_em
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'a_enviar', ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                criadora_id,
                pedido_id,
                _normalizar_dominio(dominio),
                (url or "").strip(),
                (camada or "outro").strip().lower(),
                (degrau or "manual").strip().lower(),
                contato_id,
                (destino or "").strip()[:500],
                (canal or "formulario").strip().lower(),
                (texto or "")[:20000],
                (anotacoes or "")[:4000],
                max(1, int(prazo_dias or 4)),
                (proximo_passo_em or "").strip(),
                agora,
                agora,
            ),
        )
        acao_id = cur.fetchone()["id"]
        nota_criacao = "Degrau criado; nada foi enviado pelo app."
        if (anotacoes or "").strip():
            nota_criacao = f"{nota_criacao} {(anotacoes or '').strip()[:500]}"
        conn.execute(
            "INSERT INTO acao_remocao_evento (acao_id, status, nota)"
            " VALUES (?, 'criado', ?)",
            (acao_id, nota_criacao),
        )
    return acao_id


def obter_acao_remocao(criadora_id, acao_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, criadora_id, pedido_id, dominio, url, camada, degrau,
                   contato_id, destino, canal, status, texto, anotacoes,
                   prazo_dias, enviado_em, removido_em, proximo_passo_em,
                   checagem_em, checagem_resultado, sugestao_removido,
                   declaracao_em, declaracao_usuario, autorizacao_id,
                   autorizacao_versao, em_nome_de, aprovacao_status,
                   aprovacao_modo, aprovado_por, aprovado_em, enviado_por,
                   criado_em, atualizado_em
            FROM acao_remocao WHERE criadora_id = ? AND id = ?
            """,
            (criadora_id, acao_id),
        ).fetchone()
    return dict(linha) if linha else None


def listar_acoes_remocao(criadora_id, pedido_id=None):
    sql = (
        "SELECT id, criadora_id, pedido_id, dominio, url, camada, degrau,"
        " contato_id, destino, canal, status, texto, anotacoes, prazo_dias,"
        " enviado_em, removido_em, proximo_passo_em, checagem_em,"
        " checagem_resultado, sugestao_removido, declaracao_em,"
        " declaracao_usuario, autorizacao_id, autorizacao_versao,"
        " em_nome_de, aprovacao_status, aprovacao_modo, aprovado_por,"
        " aprovado_em, enviado_por, criado_em, atualizado_em"
        " FROM acao_remocao WHERE criadora_id = ?"
    )
    parametros = [criadora_id]
    if pedido_id:
        sql += " AND pedido_id = ?"
        parametros.append(pedido_id)
    sql += " ORDER BY criado_em, id"
    with conexao() as conn:
        return [dict(linha) for linha in conn.execute(sql, parametros).fetchall()]


def listar_acoes_evento(acao_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT id, acao_id, status, nota, criado_em"
                " FROM acao_remocao_evento WHERE acao_id = ?"
                " ORDER BY criado_em, id",
                (acao_id,),
            ).fetchall()
        ]


def _avisar_remocao(criadora_id, acao_id):
    """Aviso de “saiu do ar”, uma vez por ação; nunca derruba o status."""
    try:
        from app.core import avisos

        avisos.notificar_remocao(criadora_id, acao_id)
    except Exception:
        logger.exception("Falha ao avisar a remoção da ação %s", acao_id)


def atualizar_status_acao(criadora_id, acao_id, status, nota="", proximo_passo_em=None):
    """Valida a transicao e registra um evento. Nunca envia nada."""
    from app.core import escada

    acao = obter_acao_remocao(criadora_id, acao_id)
    if acao is None:
        return None
    if not escada.pode_transicionar(acao["status"], status):
        raise ValueError(
            "Transição inválida: {} → {}.".format(
                escada.STATUS.get(acao["status"], acao["status"]),
                escada.STATUS.get(status, status),
            )
        )
    agora = _agora_utc()
    enviado_em = acao.get("enviado_em")
    removido_em = acao.get("removido_em")
    proximo = acao.get("proximo_passo_em")
    if status in ("enviado", "aguardando"):
        enviado_em = enviado_em or agora
        proximo = proximo_passo_em or escada.prazo_de_resposta(
            enviado_em, acao.get("prazo_dias") or 4
        )
    elif status == "removido":
        removido_em = agora
        proximo = None
    elif status in ("recusado", "sem_resposta", "nao_aplicavel"):
        proximo = None
    anotacoes = acao.get("anotacoes") or ""
    if (nota or "").strip():
        anotacoes = (anotacoes + "\n" + nota.strip()).strip()[:4000]
    sugestao = 0 if status == "removido" else acao.get("sugestao_removido") or 0
    with conexao() as conn:
        conn.execute(
            """
            UPDATE acao_remocao SET status = ?, enviado_em = ?, removido_em = ?,
                proximo_passo_em = ?, anotacoes = ?, sugestao_removido = ?,
                atualizado_em = ?
            WHERE criadora_id = ? AND id = ?
            """,
            (
                status,
                enviado_em,
                removido_em,
                proximo,
                anotacoes,
                sugestao,
                agora,
                criadora_id,
                acao_id,
            ),
        )
        conn.execute(
            "INSERT INTO acao_remocao_evento (acao_id, status, nota) VALUES (?, ?, ?)",
            (acao_id, status, (nota or "").strip()[:4000]),
        )
    if status == "removido":
        # Fase 5D: a remocao abre a vigilancia de reupload do link.
        try:
            from app.core import reupload

            reupload.iniciar_vigilancia(criadora_id, acao_id)
        except Exception:
            logger.exception("Falha ao abrir a vigilância da ação %s", acao_id)
        _avisar_remocao(criadora_id, acao_id)
    return obter_acao_remocao(criadora_id, acao_id)


def salvar_texto_acao(criadora_id, acao_id, texto):
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE acao_remocao SET texto = ?, atualizado_em = ?"
            " WHERE criadora_id = ? AND id = ?",
            ((texto or "")[:20000], _agora_utc(), criadora_id, acao_id),
        )
    return cur.rowcount > 0


def registrar_declaracao_acao(criadora_id, acao_id, usuario, texto):
    """Declaracao de titularidade antes de gerar o texto. Sem IP, so usuario."""
    agora = _agora_utc()
    usuario = (usuario or "").strip()[:120]
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE acao_remocao SET declaracao_em = ?, declaracao_usuario = ?,
                texto = ?, atualizado_em = ?
            WHERE criadora_id = ? AND id = ?
            """,
            (agora, usuario, (texto or "")[:20000], agora, criadora_id, acao_id),
        )
        if cur.rowcount:
            conn.execute(
                "INSERT INTO acao_remocao_evento (acao_id, status, nota)"
                " SELECT ?, status, ? FROM acao_remocao WHERE id = ?",
                (
                    acao_id,
                    f"Declaração de titularidade aceita por {usuario or 'usuário'}"
                    f" em {agora}.",
                    acao_id,
                ),
            )
    return obter_acao_remocao(criadora_id, acao_id)


def registrar_checagem_acoes(pedido_id, resultado, detalhes=None):
    """Grava o resultado da busca nas acoes ativas do pedido; nao muda status."""
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE acao_remocao SET checagem_em = ?, checagem_resultado = ?,
                sugestao_removido = ?, atualizado_em = ?
            WHERE pedido_id = ? AND status IN ('enviado', 'aguardando')
            """,
            (
                agora,
                resultado,
                1 if resultado == "ausente" else 0,
                agora,
                pedido_id,
            ),
        )
    return cur.rowcount


def listar_pedidos_com_escada(somente_ativas=False, limite=0):
    """Pedidos que ja tem degraus, com itens, para a rotina diaria."""
    sql = (
        "SELECT DISTINCT p.id, p.user_id, p.dominio, p.status, p.modelo, p.texto,"
        " p.contato_email, p.contato_url, p.provedor, p.notas, p.criado_em,"
        " p.atualizado_em, p.enviado_em, p.removido_em, p.checagem_em,"
        " p.checagem_resultado, p.checagem_json, p.proxima_checagem_em,"
        " p.sugestao_removido, p.degrau_inicial"
        " FROM pedido_remocao p JOIN acao_remocao a ON a.pedido_id = p.id"
    )
    parametros = []
    if somente_ativas:
        sql += " WHERE a.status IN ('enviado', 'aguardando')"
    sql += " ORDER BY p.id"
    if limite:
        sql += " LIMIT ?"
        parametros.append(max(1, int(limite)))
    with conexao() as conn:
        return [
            _pedido_com_itens(conn, linha) for linha in conn.execute(sql, parametros)
        ]


def reservar_rotina_diaria(nome, valor):
    """Uma execucao por dia: devolve True so para quem gravou o dia."""
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO app_settings (name, value) VALUES (?, ?)
            ON CONFLICT (name) DO UPDATE SET value = excluded.value
            WHERE app_settings.value <> excluded.value
            """,
            ((nome or "").strip(), str(valor)),
        )
    return cur.rowcount > 0


# --- Reupload e vigilancia (Fase 5D) ---------------------------------------


def obter_impressao_candidato(candidato_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT candidato_id, criadora_id, titulo_normalizado, tokens,
                   tipo_pagina, n_arquivos, tamanho_bytes, dominio,
                   nome_base_casado, criado_em, atualizado_em
            FROM impressao_candidato WHERE candidato_id = ?
            """,
            (candidato_id,),
        ).fetchone()
    if linha is None:
        return None
    item = dict(linha)
    tokens = item.get("tokens")
    if not isinstance(tokens, list):
        try:
            tokens = json.loads(tokens or "[]")
        except (TypeError, ValueError):
            tokens = []
    item["tokens"] = tokens
    return item


def salvar_impressao_candidato(
    criadora_id,
    candidato_id,
    *,
    titulo_normalizado="",
    tokens=None,
    tipo_pagina="pagina",
    n_arquivos=None,
    tamanho_bytes=None,
    dominio="",
    nome_base_casado="",
):
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO impressao_candidato (
                candidato_id, criadora_id, titulo_normalizado, tokens,
                tipo_pagina, n_arquivos, tamanho_bytes, dominio,
                nome_base_casado, criado_em, atualizado_em
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (candidato_id) DO UPDATE SET
                criadora_id = excluded.criadora_id,
                titulo_normalizado = excluded.titulo_normalizado,
                tokens = excluded.tokens,
                tipo_pagina = excluded.tipo_pagina,
                n_arquivos = excluded.n_arquivos,
                tamanho_bytes = excluded.tamanho_bytes,
                dominio = excluded.dominio,
                nome_base_casado = excluded.nome_base_casado,
                atualizado_em = excluded.atualizado_em
            """,
            (
                candidato_id,
                criadora_id,
                titulo_normalizado or "",
                _valor_json(list(tokens or [])),
                tipo_pagina or "pagina",
                n_arquivos,
                tamanho_bytes,
                dominio or "",
                nome_base_casado or "",
                agora,
                agora,
            ),
        )
    return True


def obter_candidato_por_id(candidato_id):
    with conexao() as conn:
        linha = conn.execute(
            f"SELECT {_COLUNAS_CANDIDATO} FROM search_candidates WHERE id = ?",
            (candidato_id,),
        ).fetchone()
    return dict(linha) if linha else None


def listar_candidatos_completos_da_execucao(execucao_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                f"SELECT {_COLUNAS_CANDIDATO} FROM search_candidates"
                " WHERE execucao_id = ? ORDER BY id",
                (execucao_id,),
            ).fetchall()
        ]


def listar_candidatos_novos_da_execucao(execucao_id):
    """Candidatos vistos pela primeira vez nesta execucao.

    `novo_para_criadora` sozinho nao serve: duas consultas da mesma execucao
    podem atualizar a mesma URL e apagar o sinal. A data da primeira aparicao
    comparada com a criacao da execucao e estavel.
    """
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT c.* FROM search_candidates c"
                " JOIN busca_execucao e ON e.id = c.execucao_id"
                " WHERE c.execucao_id = ?"
                "   AND c.primeira_vez_em >= e.criada_em"
                " ORDER BY c.id",
                (execucao_id,),
            ).fetchall()
        ]


def listar_candidatos_origem(criadora_id, limite=500):
    """Itens confirmados E já removidos que servem de comparação.

    Comparar com item só marcado como vazado dava alerta do tipo "parecido com
    algo que talvez seja seu". Só entra o que tem uma ação de remoção com
    status `removido`: aí o reaparecimento é um fato, não uma suspeita.
    """
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                f"SELECT {_COLUNAS_CANDIDATO} FROM search_candidates c"
                " WHERE c.user_id = ? AND c.status = 'leaked'"
                "   AND EXISTS ("
                "     SELECT 1 FROM acao_remocao a"
                "       JOIN pedido_remocao_item i ON i.pedido_id = a.pedido_id"
                "      WHERE a.criadora_id = c.user_id AND i.url = c.url"
                "        AND a.status = 'removido')"
                " ORDER BY COALESCE(c.reviewed_at, c.created_at) DESC, c.id DESC"
                " LIMIT ?",
                (criadora_id, max(1, int(limite))),
            ).fetchall()
        ]


def ids_candidatos_por_urls(criadora_id, urls):
    urls = [url for url in dict.fromkeys(urls or []) if url]
    if not urls:
        return []
    marcadores = ", ".join("?" for _ in urls)
    with conexao() as conn:
        return [
            linha["id"]
            for linha in conn.execute(
                f"SELECT id FROM search_candidates WHERE user_id = ?"
                f" AND url IN ({marcadores}) ORDER BY id",
                (criadora_id, *urls),
            ).fetchall()
        ]


def existe_alerta_reupload(criadora_id, chave_grupo):
    with conexao() as conn:
        return (
            conn.execute(
                """
                SELECT 1 FROM possivel_reupload
                WHERE criadora_id = ? AND chave_grupo = ?
                  AND status IN ('novo', 'nao_sei', 'confirmado')
                """,
                (criadora_id, chave_grupo or ""),
            ).fetchone()
            is not None
        )


def criar_possivel_reupload(
    criadora_id,
    candidato_novo_id,
    candidato_origem_id,
    nivel,
    nota,
    motivos,
    chave_grupo,
    dominio="",
):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO possivel_reupload (
                criadora_id, candidato_novo_id, candidato_origem_id, nivel,
                nota, motivos, status, chave_grupo, dominio, criado_em
            )
            VALUES (?, ?, ?, ?, ?, ?, 'novo', ?, ?, ?)
            ON CONFLICT (criadora_id, candidato_novo_id, candidato_origem_id)
            DO NOTHING
            RETURNING id
            """,
            (
                criadora_id,
                candidato_novo_id,
                candidato_origem_id,
                nivel or "baixa",
                max(0, min(100, int(nota or 0))),
                _valor_json(list(motivos or [])),
                chave_grupo or "",
                _normalizar_dominio(dominio),
                agora,
            ),
        )
        linha = cur.fetchone()
        return linha["id"] if linha else None


def _reupload_detalhado(linha) -> dict:
    item = dict(linha)
    motivos = item.get("motivos")
    if not isinstance(motivos, list):
        try:
            motivos = json.loads(motivos or "[]")
        except (TypeError, ValueError):
            motivos = []
    item["motivos"] = motivos
    return item


def _sql_reuploads_detalhados(filtro: str) -> str:
    return f"""
        SELECT pr.id, pr.criadora_id, pr.candidato_novo_id,
               pr.candidato_origem_id, pr.nivel, pr.nota, pr.motivos,
               pr.status, pr.chave_grupo, pr.dominio, pr.acao_id,
               pr.criado_em, pr.revisado_em, pr.revisado_por,
               cn.title AS novo_titulo, cn.url AS novo_url,
               cn.dominio AS novo_dominio, cn.snippet AS novo_trecho,
               io.n_arquivos AS novo_n_arquivos,
               io.tamanho_bytes AS novo_tamanho, io.tipo_pagina AS novo_tipo,
               co.title AS origem_titulo, co.url AS origem_url,
               co.dominio AS origem_dominio,
               io2.n_arquivos AS origem_n_arquivos,
               io2.tamanho_bytes AS origem_tamanho,
               io2.tipo_pagina AS origem_tipo,
               (SELECT MAX(a.removido_em) FROM acao_remocao a
                 JOIN pedido_remocao_item i ON i.pedido_id = a.pedido_id
                WHERE a.criadora_id = pr.criadora_id AND i.url = co.url
                  AND a.status = 'removido') AS origem_removido_em,
               (SELECT MAX(l.situacao_em) FROM leak_reports l
                 WHERE l.user_id = pr.criadora_id AND l.url = co.url
                   AND l.situacao = 'removido') AS origem_leak_removido_em,
               (SELECT MAX(p.id) FROM pedido_remocao_item i
                 JOIN pedido_remocao p ON p.id = i.pedido_id
                WHERE p.user_id = pr.criadora_id AND i.url = co.url)
                 AS pedido_origem_id
        FROM possivel_reupload pr
        JOIN search_candidates cn
          ON cn.id = pr.candidato_novo_id AND cn.user_id = pr.criadora_id
        JOIN search_candidates co
          ON co.id = pr.candidato_origem_id AND co.user_id = pr.criadora_id
        LEFT JOIN impressao_candidato io ON io.candidato_id = cn.id
        LEFT JOIN impressao_candidato io2 ON io2.candidato_id = co.id
        WHERE {filtro}
    """


def obter_possivel_reupload(criadora_id, reupload_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT * FROM possivel_reupload WHERE criadora_id = ? AND id = ?",
            (criadora_id, reupload_id),
        ).fetchone()
    return _reupload_detalhado(linha) if linha else None


def obter_possivel_reupload_detalhado(criadora_id, reupload_id):
    consulta = _sql_reuploads_detalhados("pr.criadora_id = ? AND pr.id = ?")
    with conexao() as conn:
        linha = conn.execute(
            f"{consulta} ORDER BY pr.criado_em DESC, pr.id DESC",
            (criadora_id, reupload_id),
        ).fetchone()
    return _reupload_detalhado(linha) if linha else None


def listar_possiveis_reuploads(criadora_id, status="novo"):
    filtro = "pr.criadora_id = ?"
    parametros = [criadora_id]
    if status:
        filtro += " AND pr.status = ?"
        parametros.append(status)
    consulta = _sql_reuploads_detalhados(filtro)
    with conexao() as conn:
        return [
            _reupload_detalhado(linha)
            for linha in conn.execute(
                f"{consulta} ORDER BY pr.criado_em DESC, pr.id DESC",
                tuple(parametros),
            ).fetchall()
        ]


def listar_possiveis_reuploads_novos(limite=100):
    consulta = _sql_reuploads_detalhados("pr.status = 'novo'")
    with conexao() as conn:
        return [
            _reupload_detalhado(linha)
            for linha in conn.execute(
                f"{consulta} ORDER BY pr.criado_em DESC, pr.id DESC LIMIT ?",
                (max(1, int(limite)),),
            ).fetchall()
        ]


def contar_possiveis_reuploads(criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(*) AS total FROM possivel_reupload"
            " WHERE criadora_id = ? AND status IN ('novo', 'nao_sei')",
            (criadora_id,),
        ).fetchone()
    return int(linha["total"] or 0) if linha else 0


def revisar_possivel_reupload(
    criadora_id, reupload_id, status, autor_id, acao_id=None
):
    if status not in {"novo", "confirmado", "descartado", "nao_sei"}:
        raise ValueError("Status de reupload inválido.")
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE possivel_reupload
               SET status = ?, revisado_em = ?, revisado_por = ?,
                   acao_id = COALESCE(?, acao_id)
             WHERE criadora_id = ? AND id = ?
            """,
            (status, agora, autor_id, acao_id, criadora_id, reupload_id),
        )
    return cur.rowcount > 0


def criar_vigilancia(
    criadora_id,
    acao_id,
    pedido_id,
    dominio,
    url,
    comeca_em,
    termina_em,
    frequencia_dias,
    proxima_em,
):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO vigilancia (
                criadora_id, acao_id, pedido_id, dominio, url, comeca_em,
                termina_em, frequencia_dias, proxima_em, status, criado_em,
                atualizado_em
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ativa', ?, ?)
            ON CONFLICT (acao_id) DO NOTHING
            RETURNING id
            """,
            (
                criadora_id,
                acao_id,
                pedido_id,
                _normalizar_dominio(dominio),
                (url or "").strip(),
                comeca_em,
                termina_em,
                max(1, int(frequencia_dias or 7)),
                proxima_em,
                agora,
                agora,
            ),
        )
        linha = cur.fetchone()
        if linha:
            return linha["id"]
        existente = conn.execute(
            "SELECT id FROM vigilancia WHERE acao_id = ?", (acao_id,)
        ).fetchone()
        return existente["id"] if existente else None


def obter_vigilancia_da_acao(criadora_id, acao_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT * FROM vigilancia WHERE criadora_id = ? AND acao_id = ?",
            (criadora_id, acao_id),
        ).fetchone()
    return dict(linha) if linha else None


def obter_vigilancia(vigilancia_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT * FROM vigilancia WHERE id = ?", (vigilancia_id,)
        ).fetchone()
    return dict(linha) if linha else None


def listar_vigilancias_ativas():
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT * FROM vigilancia WHERE status = 'ativa'"
                " ORDER BY proxima_em, id"
            ).fetchall()
        ]


def listar_acoes_removidas_sem_vigilancia():
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT a.id, a.criadora_id, a.pedido_id, a.dominio, a.url
                FROM acao_remocao a
                LEFT JOIN vigilancia v ON v.acao_id = a.id
                WHERE a.status = 'removido' AND v.id IS NULL
                ORDER BY a.id
                """
            ).fetchall()
        ]


def agendar_vigilancia(vigilancia_id, proxima_em):
    with conexao() as conn:
        conn.execute(
            "UPDATE vigilancia SET proxima_em = ?, atualizado_em = ? WHERE id = ?",
            (proxima_em, _agora_utc(), vigilancia_id),
        )


def encerrar_vigilancia(vigilancia_id):
    with conexao() as conn:
        conn.execute(
            "UPDATE vigilancia SET status = 'encerrada', atualizado_em = ?"
            " WHERE id = ?",
            (_agora_utc(), vigilancia_id),
        )


def registrar_vigilancia_consulta(
    vigilancia_id, provedor, modelo, consulta, status, resultados=0, motivo=""
):
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO vigilancia_consulta (
                vigilancia_id, provedor, modelo, consulta_exata, status,
                resultados, motivo, criada_em
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                vigilancia_id,
                (provedor or "")[:40],
                (modelo or "")[:10],
                (consulta or "")[:1000],
                status or "executada",
                int(resultados or 0),
                (motivo or "")[:300],
                _agora_utc(),
            ),
        )


def consultas_origem_vigilancia(criadora_id, url, modelos=("M1", "M2")):
    """Logs M1/M2 em que o item apareceu, com o provedor de cada execucao.

    A busca fica no `consulta_log` (posicoes_json guarda todas as URLs da
    consulta). Lemos as execucoes da criadora e filtramos a URL em Python para
    funcionar igual no SQLite e no PostgreSQL.
    """
    modelos = [item for item in modelos if item]
    if not modelos or not url:
        return []
    marcadores = ", ".join("?" for _ in modelos)
    with conexao() as conn:
        linhas = conn.execute(
            f"""
            SELECT l.modelo, l.consulta_exata, l.posicoes_json,
                   COALESCE(e.provedor, '') AS provedor
            FROM busca_execucao e
            JOIN consulta_log l ON l.execucao_id = e.id
            WHERE e.criadora_id = ? AND l.modelo IN ({marcadores})
            ORDER BY l.id DESC
            LIMIT 200
            """,
            (criadora_id, *modelos),
        ).fetchall()
    consultas = []
    vistos = set()
    for linha in linhas:
        try:
            posicoes = json.loads(linha["posicoes_json"] or "[]")
        except (TypeError, ValueError):
            continue
        urls = {
            item.get("url")
            for item in posicoes
            if isinstance(item, dict) and item.get("url")
        }
        if url not in urls:
            continue
        chave = (
            linha["provedor"] or "",
            linha["modelo"] or "",
            linha["consulta_exata"] or "",
        )
        if chave in vistos:
            continue
        vistos.add(chave)
        consultas.append(
            {
                "provedor": linha["provedor"] or "",
                "modelo": linha["modelo"] or "",
                "consulta_exata": linha["consulta_exata"] or "",
            }
        )
    return consultas


def contar_consultas_vigilancia(criadora_id):
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT vc.provedor,
                   SUM(CASE WHEN vc.status = 'executada' THEN 1 ELSE 0 END)
                     AS executadas,
                   SUM(CASE WHEN vc.status = 'pulada' THEN 1 ELSE 0 END)
                     AS puladas
            FROM vigilancia_consulta vc
            JOIN vigilancia v ON v.id = vc.vigilancia_id
            WHERE v.criadora_id = ?
            GROUP BY vc.provedor
            ORDER BY vc.provedor
            """,
            (criadora_id,),
        ).fetchall()
    return [
        {
            "provedor": linha["provedor"] or "desconhecido",
            "executadas": int(linha["executadas"] or 0),
            "puladas": int(linha["puladas"] or 0),
        }
        for linha in linhas
    ]


def registrar_reupload_confirmado(
    criadora_id, dominio, quando, ocasioes=3, janela_dias=30
):
    """Soma o reupload no dominio (global e por criadora) e marca reincidente."""
    dominio = _normalizar_dominio(dominio)
    if not dominio:
        return None
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO dominio_suspeito (
                dominio, status, origem, n_reuploads, primeira_vez_em,
                ultima_vez_em, motivos
            )
            VALUES (?, 'observado', 'reupload', 1, ?, ?, '{}')
            ON CONFLICT (dominio) DO UPDATE SET
                n_reuploads = dominio_suspeito.n_reuploads + 1,
                ultima_vez_em = excluded.ultima_vez_em
            """,
            (dominio, quando, quando),
        )
        conn.execute(
            """
            INSERT INTO dominio_reincidencia (
                criadora_id, dominio, n_reuploads, n_reincidencias,
                primeira_em, ultima_em, reincidente, atualizado_em
            )
            VALUES (?, ?, 1, 0, ?, ?, 0, ?)
            ON CONFLICT (criadora_id, dominio) DO UPDATE SET
                n_reuploads = dominio_reincidencia.n_reuploads + 1,
                ultima_em = excluded.ultima_em,
                atualizado_em = excluded.atualizado_em
            """,
            (criadora_id, dominio, quando, quando, agora),
        )
        limite = (date.fromisoformat(str(quando)[:10]) - timedelta(days=janela_dias)).isoformat()
        linha = conn.execute(
            """
            SELECT COUNT(DISTINCT SUBSTR(revisado_em, 1, 10)) AS total
            FROM possivel_reupload
            WHERE criadora_id = ? AND dominio = ? AND status = 'confirmado'
              AND revisado_em >= ?
            """,
            (criadora_id, dominio, limite),
        ).fetchone()
        total = int(linha["total"] or 0) if linha else 0
        reincidente = 1 if total >= int(ocasioes) else 0
        conn.execute(
            """
            UPDATE dominio_reincidencia
               SET n_reincidencias = ?, reincidente = ?, atualizado_em = ?
             WHERE criadora_id = ? AND dominio = ?
            """,
            (total, reincidente, agora, criadora_id, dominio),
        )
        registro = conn.execute(
            "SELECT * FROM dominio_reincidencia"
            " WHERE criadora_id = ? AND dominio = ?",
            (criadora_id, dominio),
        ).fetchone()
    return dict(registro) if registro else None


def dominio_reincidente(criadora_id, dominio):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT * FROM dominio_reincidencia"
            " WHERE criadora_id = ? AND dominio = ? AND reincidente = 1",
            (criadora_id, _normalizar_dominio(dominio)),
        ).fetchone()
    return dict(linha) if linha else None


def dominios_reincidentes(criadora_id):
    with conexao() as conn:
        return {
            linha["dominio"]: dict(linha)
            for linha in conn.execute(
                "SELECT * FROM dominio_reincidencia"
                " WHERE criadora_id = ? AND reincidente = 1",
                (criadora_id,),
            ).fetchall()
        }


def listar_reuploads_confirmados(criadora_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT pr.id, pr.criadora_id, pr.criado_em, pr.revisado_em,
                       pr.dominio, co.url AS origem_url,
                       co.dominio AS origem_dominio,
                       (SELECT MAX(a.removido_em) FROM acao_remocao a
                         JOIN pedido_remocao_item i ON i.pedido_id = a.pedido_id
                        WHERE a.criadora_id = pr.criadora_id
                          AND i.url = co.url AND a.status = 'removido')
                         AS removido_em,
                       (SELECT MAX(l.situacao_em) FROM leak_reports l
                         WHERE l.user_id = pr.criadora_id AND l.url = co.url
                           AND l.situacao = 'removido')
                         AS origem_removido_em
                FROM possivel_reupload pr
                JOIN search_candidates co
                  ON co.id = pr.candidato_origem_id
                 AND co.user_id = pr.criadora_id
                WHERE pr.criadora_id = ? AND pr.status = 'confirmado'
                ORDER BY pr.id
                """,
                (criadora_id,),
            ).fetchall()
        ]


def registrar_confirmacao_acao(criadora_id, acao_id, no_ar, nota=""):
    """Botao 'confirmo que ainda esta no ar / ja saiu', sem abrir o site."""
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE acao_remocao SET checagem_em = ?, checagem_resultado = ?,
                sugestao_removido = ?, atualizado_em = ?
            WHERE criadora_id = ? AND id = ?
            """,
            (
                agora,
                "presente" if no_ar else "ausente",
                0 if no_ar else 1,
                agora,
                criadora_id,
                acao_id,
            ),
        )
        if cur.rowcount and (nota or "").strip():
            conn.execute(
                "INSERT INTO acao_remocao_evento (acao_id, status, nota)"
                " SELECT ?, status, ? FROM acao_remocao WHERE id = ?",
                (acao_id, nota.strip()[:500], acao_id),
            )
    return cur.rowcount > 0


# --- Fase R: representacao, autorizacao e atribuicao ------------------------


def marcar_link_persistente(candidato_id, criadora_id, *, url="", dominio="", titulo="", motivo=""):
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO link_persistente
                (candidato_id, criadora_id, url, dominio, titulo, motivo,
                 status, nivel, proxima_leitura, criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, 'ativo', 'sem_dados', ?, ?, ?)
            ON CONFLICT (candidato_id) DO UPDATE SET
                status = 'ativo',
                motivo = CASE WHEN link_persistente.motivo = ''
                              THEN excluded.motivo ELSE link_persistente.motivo END,
                atualizado_em = excluded.atualizado_em
            """,
            (
                int(candidato_id),
                int(criadora_id),
                (url or "")[:1000],
                (dominio or "")[:200],
                (titulo or "")[:500],
                (motivo or "")[:200],
                agora,
                agora,
                agora,
            ),
        )
        return True


def marcar_persistentes_de_forum():
    """Candidatos confirmados em dominio de forum viram persistentes."""
    agora = _agora_utc()
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT s.id, s.user_id, s.url, s.dominio, s.title
            FROM search_candidates s
            LEFT JOIN link_persistente l ON l.candidato_id = s.id
            WHERE l.candidato_id IS NULL
              AND s.status = 'leaked'
              AND COALESCE(s.tipo_fonte, '') = 'forum'
            """
        ).fetchall()
        for linha in linhas:
            conn.execute(
                """
                INSERT INTO link_persistente
                    (candidato_id, criadora_id, url, dominio, titulo, motivo,
                     status, nivel, proxima_leitura, criado_em, atualizado_em)
                VALUES (?, ?, ?, ?, ?, 'fórum após confirmação', 'ativo',
                        'sem_dados', ?, ?, ?)
                ON CONFLICT (candidato_id) DO NOTHING
                """,
                (
                    linha["id"],
                    linha["user_id"],
                    linha["url"] or "",
                    linha["dominio"] or "",
                    (linha["title"] or "")[:500],
                    agora,
                    agora,
                    agora,
                ),
            )
        return len(linhas)


def listar_links_persistentes_para_leitura(limite=20):
    agora = _agora_utc()
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT l.candidato_id, l.criadora_id, l.url, l.dominio,
                       COALESCE(NULLIF(l.titulo, ''), s.title, '') AS titulo,
                       l.motivo, l.nivel, l.ultima_leitura, l.proxima_leitura
                FROM link_persistente l
                LEFT JOIN search_candidates s ON s.id = l.candidato_id
                WHERE l.status = 'ativo'
                  AND (l.proxima_leitura IS NULL OR l.proxima_leitura = ''
                       OR l.proxima_leitura <= ?)
                ORDER BY l.proxima_leitura, l.candidato_id
                LIMIT ?
                """,
                (agora, int(limite)),
            ).fetchall()
        ]


def obter_link_persistente(candidato_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT * FROM link_persistente WHERE candidato_id = ?",
            (int(candidato_id),),
        ).fetchone()
    return dict(linha) if linha else None


def atualizar_link_persistente(candidato_id, campos):
    permitidos = {"status", "nivel", "ultima_leitura", "proxima_leitura", "motivo"}
    atribuicoes = []
    parametros = []
    for campo, valor in (campos or {}).items():
        if campo not in permitidos:
            continue
        atribuicoes.append(f"{campo} = ?")
        parametros.append(valor)
    if "ultima_leitura" in (campos or {}) and "proxima_leitura" not in (campos or {}):
        proxima = _datetime_iso(campos["ultima_leitura"])
        if proxima:
            from datetime import timedelta

            atribuicoes.append("proxima_leitura = ?")
            parametros.append((proxima + timedelta(days=1)).isoformat())
    if not atribuicoes:
        return False
    atribuicoes.append("atualizado_em = ?")
    parametros.append(_agora_utc())
    parametros.append(int(candidato_id))
    with conexao() as conn:
        cur = conn.execute(
            f"UPDATE link_persistente SET {', '.join(atribuicoes)}"
            " WHERE candidato_id = ?",
            tuple(parametros),
        )
        return cur.rowcount > 0


def salvar_sinal_atividade(
    candidato_id,
    *,
    respostas=None,
    visualizacoes=None,
    curtidas=None,
    ultima_atividade="",
    posts_novos=None,
    posts_com_pedido=None,
    ids_posts_vistos="",
    fonte="busca",
    estado="sem_dados",
    motivos=(),
):
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO sinal_atividade
                (candidato_id, coletado_em, respostas, visualizacoes, curtidas,
                 ultima_atividade, posts_novos, posts_com_pedido,
                 ids_posts_vistos, fonte, estado, motivos)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(candidato_id),
                _agora_utc(),
                respostas,
                visualizacoes,
                curtidas,
                (ultima_atividade or "")[:40],
                posts_novos,
                posts_com_pedido,
                (ids_posts_vistos or "")[:4000],
                fonte if fonte in {"coletor", "busca"} else "busca",
                estado or "sem_dados",
                _valor_json(list(motivos or [])),
            ),
        )
        return True


def ultimo_sinal_atividade(candidato_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT candidato_id, coletado_em, respostas, visualizacoes, curtidas,
                   ultima_atividade, posts_novos, posts_com_pedido, fonte, estado,
                   motivos
            FROM sinal_atividade WHERE candidato_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (int(candidato_id),),
        ).fetchone()
    if linha is None:
        return None
    item = dict(linha)
    item["motivos"] = _lista_json(item.get("motivos"))
    return item


def listar_sinais_atividade(candidato_id, limite=30):
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT id, candidato_id, coletado_em, respostas, visualizacoes,
                   curtidas, ultima_atividade, posts_novos, posts_com_pedido,
                   fonte, estado, motivos
            FROM sinal_atividade WHERE candidato_id = ?
            ORDER BY id DESC LIMIT ?
            """,
            (int(candidato_id), int(limite)),
        ).fetchall()
    itens = []
    for linha in linhas:
        item = dict(linha)
        item["motivos"] = _lista_json(item.get("motivos"))
        itens.append(item)
    return itens


def listar_links_persistentes(status=None):
    """Links persistentes com a ultima leitura, para a tela do operador."""
    consulta = (
        "SELECT l.candidato_id, l.criadora_id, l.url, l.dominio,"
        " COALESCE(NULLIF(l.titulo, ''), s.title, '') AS titulo, l.motivo,"
        " l.status, l.nivel, l.ultima_leitura, l.proxima_leitura,"
        " (SELECT COUNT(*) FROM sinal_atividade a"
        "   WHERE a.candidato_id = l.candidato_id) AS n_leituras,"
        " (SELECT COALESCE(SUM(a.posts_com_pedido), 0) FROM sinal_atividade a"
        "   WHERE a.candidato_id = l.candidato_id) AS pedidos"
        " FROM link_persistente l"
        " LEFT JOIN search_candidates s ON s.id = l.candidato_id"
    )
    parametros = ()
    if status:
        consulta += " WHERE l.status = ?"
        parametros = (status,)
    consulta += " ORDER BY l.nivel DESC, l.ultima_leitura DESC, l.candidato_id"
    with conexao() as conn:
        itens = [dict(linha) for linha in conn.execute(consulta, parametros).fetchall()]
    for item in itens:
        item["sinais"] = listar_sinais_atividade(item["candidato_id"], limite=8)
    return itens


def registrar_coleta(
    url,
    dominio,
    backend,
    status_http,
    tamanho,
    duracao_ms,
    motivo_bloqueio,
    estado,
    gatilho,
    hash_conteudo="",
    motivo_codigo="",
):
    """Audita uma leitura do coletor. Nunca recebe conteúdo de página."""
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO coleta_log (
                url, dominio, backend, status_http, bytes, duracao_ms,
                motivo_bloqueio, motivo_codigo, estado, gatilho, hash_conteudo
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(url or "")[:2000],
                str(dominio or "")[:253],
                str(backend or "")[:20],
                int(status_http or 0),
                max(0, int(tamanho or 0)),
                max(0, int(duracao_ms or 0)),
                str(motivo_bloqueio or "")[:500],
                str(motivo_codigo or "")[:40],
                str(estado or "")[:30],
                str(gatilho or "")[:40],
                str(hash_conteudo or "")[:64],
            ),
        )


def listar_coleta_log(limite=50):
    """Últimas leituras do coletor, sem nenhum conteúdo de página."""
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT id, url, dominio, backend, status_http, bytes,"
                " duracao_ms, motivo_bloqueio, motivo_codigo, estado, gatilho,"
                " hash_conteudo, executado_em FROM coleta_log"
                " ORDER BY id DESC LIMIT ?",
                (max(1, min(int(limite), 500)),),
            ).fetchall()
        ]


def _json_texto(valor) -> str:
    return json.dumps(valor if valor is not None else [], ensure_ascii=False)


def _json_campo(valor, padrao):
    if isinstance(valor, (list, dict)):
        return valor
    try:
        dados = json.loads(valor or "")
    except (TypeError, ValueError):
        return padrao
    return dados if isinstance(dados, (list, dict)) else padrao


_AUTORIZACAO_COLUNAS = (
    "id, criadora_id, escopo, perfis, modos, inicio, fim, status,"
    " contrato_versao, contrato_referencia, contrato_arquivo, contrato_nome,"
    " contrato_anexado_em, exportado_em, contrato_excluido_em, assinada_em,"
    " metodo_assinatura, revogada_em, motivo, criado_por, criado_em,"
    " atualizado_em"
)


def _autorizacao_dict(linha):
    if linha is None:
        return None
    dados = dict(linha)
    dados["escopo"] = _json_campo(dados.get("escopo"), [])
    dados["perfis"] = _json_campo(dados.get("perfis"), [])
    dados["modos"] = _json_campo(dados.get("modos"), {})
    return dados


def criar_autorizacao(
    criadora_id,
    escopo,
    perfis,
    modos,
    contrato_versao="",
    contrato_referencia="",
    criado_por=None,
    status="pendente",
    metodo_assinatura="upload_assinado",
    fim="",
):
    from app.core import representacao

    escopo = representacao.normalizar_escopo(escopo)
    perfis = representacao.normalizar_perfis(perfis)
    modos = representacao.normalizar_modos(modos, escopo)
    status = status if status in representacao.STATUS_AUTORIZACAO else "pendente"
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO autorizacao (
                criadora_id, escopo, perfis, modos, inicio, fim, status,
                contrato_versao, contrato_referencia, metodo_assinatura,
                criado_por, criado_em, atualizado_em
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                criadora_id,
                _json_texto(escopo),
                _json_texto(perfis),
                _json_texto(modos),
                agora,
                (fim or "").strip() or None,
                status,
                (contrato_versao or "").strip()[:40],
                (contrato_referencia or "").strip()[:200],
                (metodo_assinatura or "").strip()[:40],
                criado_por,
                agora,
                agora,
            ),
        )
        autorizacao_id = cur.fetchone()["id"]
    registrar_evento_autorizacao(
        autorizacao_id,
        criadora_id,
        "criada",
        f"Autorização criada com {len(escopo)} escopo(s); status {status}.",
    )
    return autorizacao_id


def obter_autorizacao(autorizacao_id, criadora_id=None):
    sql = f"SELECT {_AUTORIZACAO_COLUNAS} FROM autorizacao WHERE id = ?"
    parametros = [autorizacao_id]
    if criadora_id:
        sql += " AND criadora_id = ?"
        parametros.append(criadora_id)
    with conexao() as conn:
        linha = conn.execute(sql, parametros).fetchone()
    return _autorizacao_dict(linha)


def listar_autorizacoes(criadora_id):
    with conexao() as conn:
        linhas = conn.execute(
            f"SELECT {_AUTORIZACAO_COLUNAS} FROM autorizacao"
            " WHERE criadora_id = ? ORDER BY criado_em DESC, id DESC",
            (criadora_id,),
        ).fetchall()
    return [_autorizacao_dict(linha) for linha in linhas]


def autorizacao_vigente(criadora_id, agora=None):
    """A autorização ativa mais recente, se ainda estiver na vigência."""
    from app.core import representacao

    todas = listar_autorizacoes(criadora_id)
    for item in todas:
        if representacao.ativa(item, agora):
            return item
    return None


def atualizar_escopo_autorizacao(
    autorizacao_id, criadora_id, escopo, perfis, modos, ator=None, ator_label=""
):
    """Muda escopos, perfis e modos. Só antes de revogar; fica registrado."""
    from app.core import representacao

    atual = obter_autorizacao(autorizacao_id, criadora_id)
    if atual is None:
        return None
    if atual["status"] == "revogada":
        raise ValueError("Autorização revogada não pode ser alterada.")
    escopo = representacao.normalizar_escopo(escopo)
    perfis = representacao.normalizar_perfis(perfis)
    modos = representacao.normalizar_modos(modos, escopo)
    with conexao() as conn:
        conn.execute(
            """
            UPDATE autorizacao SET escopo = ?, perfis = ?, modos = ?,
                atualizado_em = ?
            WHERE id = ? AND criadora_id = ?
            """,
            (
                _json_texto(escopo),
                _json_texto(perfis),
                _json_texto(modos),
                _agora_utc(),
                autorizacao_id,
                criadora_id,
            ),
        )
    registrar_evento_autorizacao(
        autorizacao_id,
        criadora_id,
        "escopo",
        f"Escopos ligados: {', '.join(escopo) or 'nenhum'}; "
        f"perfis cobertos: {', '.join(str(item) for item in perfis) or 'nenhum'}.",
        ator=ator,
        ator_label=ator_label,
    )
    return obter_autorizacao(autorizacao_id, criadora_id)


def assinar_autorizacao(
    autorizacao_id,
    criadora_id,
    metodo_assinatura,
    contrato_versao="",
    contrato_referencia="",
    ator=None,
    ator_label="",
):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE autorizacao SET status = 'ativa', assinada_em = ?,
                inicio = ?, metodo_assinatura = ?,
                contrato_versao = COALESCE(NULLIF(?, ''), contrato_versao),
                contrato_referencia = COALESCE(NULLIF(?, ''), contrato_referencia),
                atualizado_em = ?
            WHERE id = ? AND criadora_id = ? AND status = 'pendente'
            """,
            (
                agora,
                agora,
                (metodo_assinatura or "upload_assinado")[:40],
                (contrato_versao or "").strip()[:40],
                (contrato_referencia or "").strip()[:200],
                agora,
                autorizacao_id,
                criadora_id,
            ),
        )
        if not cur.rowcount:
            return None
    registrar_evento_autorizacao(
        autorizacao_id,
        criadora_id,
        "assinatura",
        f"Contrato {contrato_versao or ''} assinado por fora do app"
        f" ({metodo_assinatura or 'upload_assinado'}).",
        ator=ator,
        ator_label=ator_label,
    )
    return obter_autorizacao(autorizacao_id, criadora_id)


def anexar_contrato(
    autorizacao_id,
    criadora_id,
    arquivo,
    nome_arquivo="",
    contrato_versao="",
    contrato_referencia="",
    ator=None,
    ator_label="",
):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE autorizacao SET contrato_arquivo = ?, contrato_nome = ?,
                contrato_anexado_em = ?,
                contrato_versao = COALESCE(NULLIF(?, ''), contrato_versao),
                contrato_referencia = COALESCE(NULLIF(?, ''), contrato_referencia),
                atualizado_em = ?
            WHERE id = ? AND criadora_id = ?
            """,
            (
                (arquivo or "").strip()[:300],
                (nome_arquivo or "").strip()[:200],
                agora,
                (contrato_versao or "").strip()[:40],
                (contrato_referencia or "").strip()[:200],
                agora,
                autorizacao_id,
                criadora_id,
            ),
        )
        if not cur.rowcount:
            return None
    registrar_evento_autorizacao(
        autorizacao_id,
        criadora_id,
        "contrato",
        f"PDF assinado anexado ({nome_arquivo or arquivo}).",
        ator=ator,
        ator_label=ator_label,
    )
    return obter_autorizacao(autorizacao_id, criadora_id)


def mudar_status_autorizacao(
    autorizacao_id, criadora_id, novo_status, motivo="", ator=None, ator_label=""
):
    """Suspende ou revoga em um toque; cancela a fila ainda não enviada."""
    from app.core import representacao

    if novo_status not in {"suspensa", "revogada", "ativa"}:
        raise ValueError("Status de autorização inválido.")
    atual = obter_autorizacao(autorizacao_id, criadora_id)
    if atual is None:
        return None
    if atual["status"] == "revogada" and novo_status != "revogada":
        raise ValueError("Autorização revogada não volta atrás.")
    agora = _agora_utc()
    revogada_em = agora if novo_status == "revogada" else atual.get("revogada_em")
    with conexao() as conn:
        conn.execute(
            """
            UPDATE autorizacao SET status = ?, motivo = ?, revogada_em = ?,
                atualizado_em = ?
            WHERE id = ? AND criadora_id = ?
            """,
            (
                novo_status,
                (motivo or "").strip()[:500],
                revogada_em,
                agora,
                autorizacao_id,
                criadora_id,
            ),
        )
    canceladas = 0
    if novo_status in {"suspensa", "revogada"}:
        canceladas = cancelar_fila_da_autorizacao(
            autorizacao_id,
            f"Fila cancelada: autorização {representacao.STATUS_AUTORIZACAO[novo_status].lower()}.",
        )
    registrar_evento_autorizacao(
        autorizacao_id,
        criadora_id,
        novo_status,
        (motivo or "").strip()[:500]
        or f"Autorização {representacao.STATUS_AUTORIZACAO[novo_status].lower()}.",
        ator=ator,
        ator_label=ator_label,
    )
    return {
        "autorizacao": obter_autorizacao(autorizacao_id, criadora_id),
        "canceladas": canceladas,
    }


def cancelar_fila_da_autorizacao(autorizacao_id, motivo=""):
    """Marca como não aplicáveis as ações ainda não enviadas desta autorização."""
    agora = _agora_utc()
    nota = (motivo or "Ação cancelada pela criadora.")[:500]
    with conexao() as conn:
        pendentes = conn.execute(
            "SELECT id FROM acao_remocao WHERE autorizacao_id = ?"
            " AND status = 'a_enviar'",
            (autorizacao_id,),
        ).fetchall()
        for linha in pendentes:
            conn.execute(
                """
                UPDATE acao_remocao SET status = 'nao_aplicavel',
                    proximo_passo_em = NULL, atualizado_em = ?
                WHERE id = ?
                """,
                (agora, linha["id"]),
            )
            conn.execute(
                "INSERT INTO acao_remocao_evento (acao_id, status, nota)"
                " VALUES (?, 'nao_aplicavel', ?)",
                (linha["id"], nota),
            )
    return len(pendentes)


def registrar_evento_autorizacao(
    autorizacao_id,
    criadora_id,
    tipo,
    detalhe="",
    ator=None,
    ator_label="",
    em_nome_de=None,
):
    dados_ator = dict(ator) if ator else {}
    rotulo = (ator_label or "")[:80] or (
        dados_ator.get("username") or dados_ator.get("public_name") or ""
    )[:80]
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO autorizacao_evento
                (autorizacao_id, criadora_id, ator_id, ator_label, em_nome_de,
                 tipo, detalhe, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                autorizacao_id,
                criadora_id,
                dados_ator.get("id"),
                rotulo,
                em_nome_de if em_nome_de is not None else criadora_id,
                (tipo or "evento")[:40],
                (detalhe or "")[:1000],
                _agora_utc(),
            ),
        )


def listar_eventos_autorizacao(autorizacao_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT id, autorizacao_id, criadora_id, ator_id, ator_label,"
                " em_nome_de, tipo, detalhe, criado_em FROM autorizacao_evento"
                " WHERE autorizacao_id = ? ORDER BY criado_em, id",
                (autorizacao_id,),
            ).fetchall()
        ]


def obter_autorizacao_do_registro(autorizacao_id, criadora_id=None):
    return obter_autorizacao(autorizacao_id, criadora_id)


# --- Atribuicao operador <-> criadora --------------------------------------


def listar_atribuicoes(operador_id=None):
    sql = (
        "SELECT a.id, a.operador_id, a.criadora_id, a.criado_em,"
        " COALESCE(o.public_name, o.username) AS operador_nome,"
        " o.username AS operador_username,"
        " COALESCE(c.public_name, c.username) AS criadora_nome,"
        " c.username AS criadora_username"
        " FROM atribuicao a"
        " JOIN users o ON o.id = a.operador_id"
        " JOIN users c ON c.id = a.criadora_id"
    )
    parametros = []
    if operador_id:
        sql += " WHERE a.operador_id = ?"
        parametros.append(operador_id)
    sql += " ORDER BY criadora_nome, operador_nome"
    with conexao() as conn:
        return [dict(linha) for linha in conn.execute(sql, parametros).fetchall()]


def atribuir_operador(operador_id, criadora_id):
    with conexao() as conn:
        operador = conn.execute(
            "SELECT id, role FROM users WHERE id = ?", (operador_id,)
        ).fetchone()
        criadora = conn.execute(
            "SELECT id, role FROM users WHERE id = ?", (criadora_id,)
        ).fetchone()
        if not operador or operador["role"] not in {"operador", "admin"}:
            raise ValueError("Escolha um operador válido.")
        if not criadora or criadora["role"] not in {"cliente", "admin"}:
            raise ValueError("Escolha uma criadora válida.")
        try:
            conn.execute(
                "INSERT INTO atribuicao (operador_id, criadora_id, criado_em)"
                " VALUES (?, ?, ?)",
                (operador_id, criadora_id, _agora_utc()),
            )
        except INTEGRITY_ERRORS:
            return False
    return True


def remover_atribuicao(operador_id, criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM atribuicao WHERE operador_id = ? AND criadora_id = ?",
            (operador_id, criadora_id),
        )
        return cur.rowcount > 0


def criadoras_do_operador(operador_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT u.id, u.username, u.public_name, u.public_handle, u.email"
                " FROM atribuicao a JOIN users u ON u.id = a.criadora_id"
                " WHERE a.operador_id = ?"
                " ORDER BY LOWER(COALESCE(u.public_name, u.username))",
                (operador_id,),
            ).fetchall()
        ]


def operadores_da_criadora(criadora_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT u.id, u.username, u.public_name, u.email"
                " FROM atribuicao a JOIN users u ON u.id = a.operador_id"
                " WHERE a.criadora_id = ? ORDER BY u.username",
                (criadora_id,),
            ).fetchall()
        ]


def criadora_atribuida(operador_id, criadora_id) -> bool:
    with conexao() as conn:
        return (
            conn.execute(
                "SELECT 1 FROM atribuicao WHERE operador_id = ? AND criadora_id = ?",
                (operador_id, criadora_id),
            ).fetchone()
            is not None
        )


def listar_operadores():
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT id, username, public_name, email FROM users"
                " WHERE role IN ('operador', 'admin')"
                " ORDER BY LOWER(COALESCE(public_name, username))"
            ).fetchall()
        ]


# --- Pedidos de acao e avisos ao operador -----------------------------------


def criar_pedido_acao(
    criadora_id, criado_por, origem, descricao, alvo_tipo="", alvo_id=""
):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO pedido_acao (
                criadora_id, criado_por, origem, alvo_tipo, alvo_id, descricao,
                status, criado_em, atualizado_em
            )
            VALUES (?, ?, ?, ?, ?, ?, 'aberto', ?, ?)
            RETURNING id
            """,
            (
                criadora_id,
                criado_por,
                "operador" if origem == "operador" else "criadora",
                (alvo_tipo or "")[:40],
                str(alvo_id or "")[:120],
                (descricao or "").strip()[:2000],
                agora,
                agora,
            ),
        )
        return cur.fetchone()["id"]


def listar_pedidos_acao(criadora_id=None, status=None, origem=None, limite=50):
    sql = (
        "SELECT p.id, p.criadora_id, p.criado_por, p.origem, p.alvo_tipo,"
        " p.alvo_id, p.descricao, p.status, p.resposta, p.criado_em,"
        " p.atualizado_em, COALESCE(u.public_name, u.username) AS criado_por_nome"
        " FROM pedido_acao p LEFT JOIN users u ON u.id = p.criado_por"
    )
    filtros = []
    parametros = []
    if criadora_id:
        filtros.append("p.criadora_id = ?")
        parametros.append(criadora_id)
    if status:
        filtros.append("p.status = ?")
        parametros.append(status)
    if origem:
        filtros.append("p.origem = ?")
        parametros.append(origem)
    if filtros:
        sql += " WHERE " + " AND ".join(filtros)
    sql += " ORDER BY p.criado_em DESC, p.id DESC LIMIT ?"
    parametros.append(max(1, int(limite)))
    with conexao() as conn:
        return [dict(linha) for linha in conn.execute(sql, parametros).fetchall()]


def responder_pedido_acao(pedido_id, resposta, status="atendido"):
    if status not in {"aberto", "atendido", "recusado"}:
        raise ValueError("Status de pedido inválido.")
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE pedido_acao SET status = ?, resposta = ?, atualizado_em = ?"
            " WHERE id = ?",
            (status, (resposta or "").strip()[:2000], _agora_utc(), pedido_id),
        )
        return cur.rowcount > 0


def criar_notificacao_operador(operador_id, tipo, mensagem, criadora_id=None):
    with conexao() as conn:
        conn.execute(
            "INSERT INTO notificacao_operador"
            " (operador_id, criadora_id, tipo, mensagem, criado_em)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                operador_id,
                criadora_id,
                (tipo or "aviso")[:40],
                (mensagem or "")[:500],
                _agora_utc(),
            ),
        )


def notificar_operadores_da_criadora(criadora_id, tipo, mensagem):
    for operador in operadores_da_criadora(criadora_id):
        criar_notificacao_operador(operador["id"], tipo, mensagem, criadora_id)


def listar_notificacoes_operador(operador_id, apenas_pendentes=True):
    sql = (
        "SELECT n.id, n.operador_id, n.criadora_id, n.tipo, n.mensagem,"
        " n.criado_em, n.lido_em, COALESCE(u.public_name, u.username) AS criadora_nome"
        " FROM notificacao_operador n"
        " LEFT JOIN users u ON u.id = n.criadora_id WHERE n.operador_id = ?"
    )
    if apenas_pendentes:
        sql += " AND n.lido_em IS NULL"
    sql += " ORDER BY n.criado_em DESC, n.id DESC LIMIT 100"
    with conexao() as conn:
        return [dict(linha) for linha in conn.execute(sql, (operador_id,)).fetchall()]


def marcar_notificacao_lida(notificacao_id, operador_id):
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE notificacao_operador SET lido_em = ?"
            " WHERE id = ? AND operador_id = ?",
            (_agora_utc(), notificacao_id, operador_id),
        )
        return cur.rowcount > 0


# --- Conferencia de perfis e lembrete ---------------------------------------


def registrar_conferencia_perfil(perfil_id, criadora_id, conferido_por, como="manual"):
    """Conferência manual do operador: data, como e quem. Não é o código na bio."""
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE perfil_monitorado SET conferido_em = ?, conferido_por = ?,
                conferido_como = ?
            WHERE id = ? AND criadora_id = ?
            """,
            (agora, (conferido_por or "")[:80], (como or "manual")[:40], perfil_id, criadora_id),
        )
        return cur.rowcount > 0


def confirmar_perfil_monitorado(perfil_id, criadora_id, como="com_previa", resumo=""):
    """Confirmação da criadora em um perfil, com o tipo e o resumo da prévia."""
    from app.core import representacao

    agora = _agora_utc()
    prazo = representacao.proximo_lembrete(dias_lembrete_perfis())
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE perfil_monitorado
            SET confirmado_pela_criadora_em = ?, proximo_lembrete_em = ?,
                confirmado_como = ?, confirmacao_resumo = ?
            WHERE id = ? AND criadora_id = ?
            """,
            (
                agora,
                prazo,
                (como or "com_previa")[:20],
                (resumo or "")[:2000],
                perfil_id,
                criadora_id,
            ),
        )
        return cur.rowcount > 0


def confirmar_perfis_criadora(criadora_id, dias=30, perfil_ids=None):
    """A criadora confirma os próprios perfis; reinicia o lembrete."""
    from app.core import representacao

    agora = _agora_utc()
    prazo = representacao.proximo_lembrete(dias)
    sql = (
        "UPDATE perfil_monitorado SET confirmado_pela_criadora_em = ?,"
        " proximo_lembrete_em = ? WHERE criadora_id = ?"
    )
    parametros = [agora, prazo, criadora_id]
    ids = [int(item) for item in perfil_ids or [] if str(item).isdigit()]
    if ids:
        sql += " AND id IN (" + ",".join("?" for _ in ids) + ")"
        parametros.extend(ids)
    with conexao() as conn:
        cur = conn.execute(sql, parametros)
        return cur.rowcount


def dias_lembrete_perfis() -> int:
    from app.core import representacao

    padrao = os.getenv(
        "LEMBRETE_PERFIS_DIAS", str(representacao.LEMBRETE_DIAS_PADRAO)
    ).strip()
    try:
        return max(1, int(obter_configuracao("lembrete_perfis_dias", padrao)))
    except (TypeError, ValueError):
        return representacao.LEMBRETE_DIAS_PADRAO


def perfis_com_lembrete_vencido(agora=None):
    """Perfis ativos cuja criadora ainda não confirmou dentro do prazo."""
    from app.core import representacao

    with conexao() as conn:
        linhas = conn.execute(
            "SELECT id, criadora_id, plataforma, arroba, status,"
            " confirmado_pela_criadora_em, proximo_lembrete_em"
            " FROM perfil_monitorado WHERE status = 'ativo'"
            " ORDER BY criadora_id, id"
        ).fetchall()
    return representacao.perfis_para_confirmar([dict(linha) for linha in linhas], agora)


# --- Consultas de perfil por plataforma (card P1) ---------------------------


def registrar_resolucao_perfil(
    criadora_id,
    plataforma,
    arroba,
    estrategia,
    estado,
    duracao_ms=0,
    motivo="",
):
    """Uma linha por tentativa de encontrar o perfil público."""
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO perfil_resolucao
                (criadora_id, plataforma, arroba, estrategia, estado,
                 duracao_ms, motivo, criado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                int(criadora_id or 0) or None,
                (plataforma or "")[:40],
                (arroba or "")[:60],
                (estrategia or "")[:40],
                (estado or "")[:30],
                max(0, int(duracao_ms or 0)),
                (motivo or "")[:200],
                _agora_utc(),
            ),
        )
        linha = cur.fetchone()
        return linha["id"] if linha else None


def registrar_perfil_descoberta(
    criadora_id,
    arroba_informado,
    plataforma,
    arroba,
    url,
    status,
    provedor="",
    nome="",
    link="",
    motivo="",
    consumo=0,
):
    """Guarda um site checado na descoberta de contas e devolve o id."""
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO perfil_descoberta
                (criadora_id, arroba_informado, plataforma, arroba, url,
                 status, provedor, nome, link, motivo, consumo, criado_em,
                 atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                int(criadora_id),
                (arroba_informado or "")[:60],
                (plataforma or "")[:40],
                (arroba or "")[:60],
                (url or "")[:500],
                (status or "")[:30],
                (provedor or "")[:40],
                (nome or "")[:200],
                (link or "")[:500],
                (motivo or "")[:200],
                max(0, int(consumo or 0)),
                _agora_utc(),
                _agora_utc(),
            ),
        )
        linha = cur.fetchone()
        return linha["id"] if linha else None


def atualizar_status_perfil_descoberta(descoberta_id, criadora_id, status):
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE perfil_descoberta
            SET status = ?, atualizado_em = ?
            WHERE id = ? AND criadora_id = ?
            """,
            ((status or "")[:30], _agora_utc(), descoberta_id, criadora_id),
        )
        return cur.rowcount > 0


def obter_perfil_descoberta(descoberta_id, criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT id, criadora_id, arroba_informado, plataforma, arroba,
                   url, status, provedor, nome, link, motivo, consumo,
                   criado_em, atualizado_em
            FROM perfil_descoberta
            WHERE id = ? AND criadora_id = ?
            """,
            (descoberta_id, criadora_id),
        ).fetchone()
    return dict(linha) if linha else None


def listar_perfil_descoberta(criadora_id, limite=50):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT id, criadora_id, arroba_informado, plataforma, arroba,
                       url, status, provedor, nome, link, motivo, consumo,
                       criado_em, atualizado_em
                FROM perfil_descoberta
                WHERE criadora_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (criadora_id, max(1, min(500, int(limite or 50)))),
            ).fetchall()
        ]


def _criar_tabelas_limite_taxa(conn):
    """Contador diario do limite global dos provedores (Search e Fetch).

    Fica no banco, e nao em memoria ou Redis, para sobreviver a deploy e
    reinicio e valer para todos os processos que chamam o provedor.
    """
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS limite_uso_diario (
            chave TEXT NOT NULL,
            dia TEXT NOT NULL,
            total INTEGER NOT NULL DEFAULT 0,
            atualizado_em TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (chave, dia)
        )
        """
    )


def reservar_uso_limite(chave, dia, quantidade=1):
    """Soma ao contador do dia e devolve o total de hoje (atualizado)."""
    quantidade = max(1, int(quantidade or 1))
    with conexao() as conn:
        linha = conn.execute(
            """
            INSERT INTO limite_uso_diario (chave, dia, total, atualizado_em)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (chave, dia) DO UPDATE
            SET total = limite_uso_diario.total + excluded.total,
                atualizado_em = excluded.atualizado_em
            RETURNING total
            """,
            (str(chave or "")[:40], str(dia or ""), quantidade, _agora_utc()),
        ).fetchone()
    return int(linha["total"] or 0) if linha else quantidade


def uso_limite_do_dia(chave, dia):
    """Total do dia ja contado no banco, sem reservar nada."""
    with conexao() as conn:
        linha = conn.execute(
            "SELECT total FROM limite_uso_diario WHERE chave = ? AND dia = ?",
            (str(chave or "")[:40], str(dia or "")),
        ).fetchone()
    return int(linha["total"] or 0) if linha else 0


def registrar_consumo_api(criadora_id, etapa, provedor, quantidade=1):
    """Soma o consumo de uma chamada a um provedor em uma etapa do cadastro."""
    quantidade = int(quantidade or 0)
    if quantidade <= 0 or not criadora_id:
        return
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO consumo_api
                (criadora_id, etapa, provedor, quantidade, criado_em)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                int(criadora_id),
                (etapa or "")[:80],
                (provedor or "")[:40],
                quantidade,
                _agora_utc(),
            ),
        )


def consumo_api_por_cadastro(dias=7):
    """Consumo por criadora e etapa, separado por provedor (admin)."""
    dias = max(1, min(90, int(dias)))
    corte = (
        datetime.now(timezone.utc) - timedelta(days=dias - 1)
    ).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT c.criadora_id, u.username, u.public_name, c.etapa,
                   SUM(CASE WHEN c.provedor = 'serpapi'
                            THEN c.quantidade ELSE 0 END) AS serpapi,
                   SUM(CASE WHEN c.provedor = 'tinyfish_search'
                            THEN c.quantidade ELSE 0 END) AS tinyfish_search,
                   SUM(CASE WHEN c.provedor = 'tinyfish_fetch'
                            THEN c.quantidade ELSE 0 END) AS tinyfish_fetch,
                   SUM(c.quantidade) AS total
            FROM consumo_api c JOIN users u ON u.id = c.criadora_id
            WHERE c.criado_em >= ?
            GROUP BY c.criadora_id, u.username, u.public_name, c.etapa
            ORDER BY total DESC, c.etapa
            """,
            (corte,),
        ).fetchall()
    return [
        {
            "criadora_id": linha["criadora_id"],
            "nome": linha["public_name"] or linha["username"],
            "etapa": linha["etapa"],
            "serpapi": int(linha["serpapi"] or 0),
            "tinyfish_search": int(linha["tinyfish_search"] or 0),
            "tinyfish_fetch": int(linha["tinyfish_fetch"] or 0),
            "total": int(linha["total"] or 0),
        }
        for linha in linhas
    ]


def consumo_api_hoje():
    """Consumo de hoje (dia de Brasilia) por provedor, em todas as etapas."""
    from app.core import datas

    inicio = datas.inicio_do_dia().isoformat()
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT provedor, SUM(quantidade) AS total
            FROM consumo_api
            WHERE criado_em >= ?
            GROUP BY provedor
            """,
            (inicio,),
        ).fetchall()
    totais = {"serpapi": 0, "tinyfish_search": 0, "tinyfish_fetch": 0}
    for linha in linhas:
        totais[str(linha["provedor"] or "")] = int(linha["total"] or 0)
    return totais


def listar_resolucoes_perfil(limite=100):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                """
                SELECT id, criadora_id, plataforma, arroba, estrategia, estado,
                       duracao_ms, motivo, criado_em
                FROM perfil_resolucao
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, min(500, int(limite or 100))),),
            ).fetchall()
        ]


def contar_resolucoes_perfil_dia(criadora_id):
    """Perfis consultados hoje, para o limite por criadora.

    Uma consulta de perfil pode gravar várias linhas (uma por estratégia) e a
    busca do passo 1 consulta todas as plataformas de uma vez. Contando linha
    a linha, uma única busca gastava o limite do dia inteiro e as contas que
    não estavam em cache deixavam de aparecer.
    """
    hoje = _agora_utc()[:10]
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(DISTINCT plataforma || '@' || arroba) AS total"
            " FROM perfil_resolucao"
            " WHERE criadora_id = ? AND substr(criado_em, 1, 10) = ?",
            (criadora_id, hoje),
        ).fetchone()
    return int(linha["total"] or 0) if linha else 0


def resumo_resolucoes_perfil(dias=7):
    """Taxa de sucesso por plataforma e estratégia, sem conteúdo do perfil."""
    from datetime import datetime, timedelta, timezone

    corte = (
        datetime.now(timezone.utc) - timedelta(days=max(1, int(dias or 7)))
    ).isoformat()
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT plataforma, estrategia, estado, COUNT(*) AS total
            FROM perfil_resolucao
            WHERE criado_em >= ?
            GROUP BY plataforma, estrategia, estado
            """,
            (corte,),
        ).fetchall()
    por_chave: dict[tuple[str, str], dict] = {}
    for linha in linhas:
        chave = (linha["plataforma"], linha["estrategia"])
        item = por_chave.setdefault(
            chave,
            {
                "plataforma": linha["plataforma"],
                "estrategia": linha["estrategia"],
                "total": 0,
                "sucessos": 0,
                "falhas": 0,
                "bloqueados": 0,
            },
        )
        total = int(linha["total"] or 0)
        item["total"] += total
        if linha["estado"] == "encontrado":
            item["sucessos"] += total
        elif linha["estado"] == "bloqueado":
            item["bloqueados"] += total
        else:
            item["falhas"] += total
    itens = list(por_chave.values())
    for item in itens:
        item["taxa"] = (
            round(100 * item["sucessos"] / item["total"]) if item["total"] else 0
        )
    itens.sort(key=lambda item: (item["plataforma"], item["estrategia"]))
    return itens


# --- Trava, aprovacao e envio em nome da criadora ---------------------------


def midias_confirmadas(criadora_id, urls) -> bool:
    """Todas as URLs do pedido já foram marcadas “é meu” pela criadora?"""
    urls = [str(item or "").strip() for item in urls or [] if str(item or "").strip()]
    if not urls:
        return False
    return all(site_vazado_existe(criadora_id, url) for url in urls)


def aprovar_acao(criadora_id, acao_id, aprovador, autorizacao, nota=""):
    if autorizacao is None:
        raise ValueError("Sem autorização ativa para aprovar.")
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE acao_remocao SET aprovacao_status = 'aprovada',
                aprovacao_modo = ?, autorizacao_id = ?, autorizacao_versao = ?,
                aprovado_por = ?, aprovado_em = ?, atualizado_em = ?
            WHERE criadora_id = ? AND id = ? AND status = 'a_enviar'
            """,
            (
                autorizacao.get("modo") or "",
                autorizacao.get("id"),
                autorizacao.get("contrato_versao") or "",
                aprovador
                if isinstance(aprovador, int)
                else (dict(aprovador).get("id") if aprovador else None),
                agora,
                agora,
                criadora_id,
                acao_id,
            ),
        )
        if cur.rowcount:
            conn.execute(
                "INSERT INTO acao_remocao_evento (acao_id, status, nota)"
                " VALUES (?, 'aprovada', ?)",
                (acao_id, (nota or "Ação aprovada pela criadora.")[:500]),
            )
    return cur.rowcount > 0


def marcar_acao_enviada_pelo_operador(
    criadora_id, acao_id, operador, autorizacao, resultado="enviado", nota=""
):
    """Registra o envio que o operador fez por fora, em nome da criadora."""
    from app.core import escada

    acao = obter_acao_remocao(criadora_id, acao_id)
    if acao is None:
        return None
    if acao.get("status") != "a_enviar":
        raise ValueError("Só um degrau ainda não enviado pode ser registrado agora.")
    agora = _agora_utc()
    dados_operador = dict(operador) if operador else {}
    proximo = escada.prazo_de_resposta(agora, acao.get("prazo_dias") or 4)
    novo_status = resultado if resultado in {"enviado", "aguardando", "removido", "recusado"} else "enviado"
    removido_em = agora if novo_status == "removido" else None
    with conexao() as conn:
        conn.execute(
            """
            UPDATE acao_remocao SET status = ?, enviado_em = ?,
                removido_em = ?, proximo_passo_em = ?, enviado_por = ?,
                em_nome_de = ?, autorizacao_id = ?, autorizacao_versao = ?,
                atualizado_em = ?
            WHERE criadora_id = ? AND id = ?
            """,
            (
                novo_status,
                agora,
                removido_em,
                None if removido_em else proximo,
                dados_operador.get("id"),
                criadora_id,
                (autorizacao or {}).get("id"),
                (autorizacao or {}).get("contrato_versao") or "",
                agora,
                criadora_id,
                acao_id,
            ),
        )
        conn.execute(
            "INSERT INTO acao_remocao_evento (acao_id, status, nota)"
            " VALUES (?, ?, ?)",
            (
                acao_id,
                novo_status,
                f"Enviado por {dados_operador.get('username') or 'operador'}"
                f" em nome da criadora, sob a autorização"
                f" {(autorizacao or {}).get('id')}."
                f" {(nota or '').strip()}",
            ),
        )
    if novo_status == "removido":
        try:
            from app.core import reupload

            reupload.iniciar_vigilancia(criadora_id, acao_id)
        except Exception:
            logger.exception("Falha ao abrir a vigilância da ação %s", acao_id)
        _avisar_remocao(criadora_id, acao_id)
    return obter_acao_remocao(criadora_id, acao_id)


def listar_fila_operador(operador_id, limite=200, todas=False):
    """Ações atribuídas ao operador (ou todas, para o admin), por prazo."""
    sql = (
        "SELECT a.id, a.criadora_id, a.pedido_id, a.dominio, a.camada, a.degrau,"
        " a.destino, a.canal, a.status, a.prazo_dias, a.proximo_passo_em,"
        " a.autorizacao_id, a.autorizacao_versao, a.aprovacao_status,"
        " a.aprovacao_modo, a.enviado_por, a.criado_em,"
        " COALESCE(u.public_name, u.username) AS criadora_nome,"
        " p.status AS pedido_status"
        " FROM acao_remocao a"
        " JOIN atribuicao at ON at.criadora_id = a.criadora_id"
        " JOIN users u ON u.id = a.criadora_id"
        " JOIN pedido_remocao p ON p.id = a.pedido_id"
        + ("" if todas else " WHERE at.operador_id = ?")
        + " ORDER BY CASE WHEN a.proximo_passo_em IS NULL THEN 1 ELSE 0 END,"
        " a.proximo_passo_em, a.id"
        " LIMIT ?"
    )
    parametros = [max(1, int(limite))] if todas else [operador_id, max(1, int(limite))]
    with conexao() as conn:
        return [
            dict(linha) for linha in conn.execute(sql, parametros).fetchall()
        ]


def indicadores_operador(operador_id):
    from app.core import escada, representacao

    agora = escada.hoje().isoformat()
    fila = listar_fila_operador(operador_id)
    autorizacoes = {}
    indicadores = {
        "fila": len(fila),
        "a_enviar": 0,
        "vencendo": 0,
        "aguardando_criadora": 0,
        "sem_autorizacao": 0,
        "autorizacoes_perto_do_fim": 0,
    }
    for item in fila:
        if item["status"] == "a_enviar":
            indicadores["a_enviar"] += 1
            if item["proximo_passo_em"] and item["proximo_passo_em"][:10] <= agora:
                indicadores["vencendo"] += 1
            if item["aprovacao_status"] == "pendente":
                indicadores["aguardando_criadora"] += 1
            if not item["autorizacao_id"]:
                indicadores["sem_autorizacao"] += 1
    for criadora in criadoras_do_operador(operador_id):
        if criadora["id"] in autorizacoes:
            continue
        vigente = autorizacao_vigente(criadora["id"])
        autorizacoes[criadora["id"]] = vigente
        fim = (vigente or {}).get("fim")
        if fim:
            try:
                dias = (
                    datetime.fromisoformat(str(fim)[:10]).date()
                    - datetime.now(timezone.utc).date()
                ).days
                if 0 <= dias <= 30:
                    indicadores["autorizacoes_perto_do_fim"] += 1
            except ValueError:
                pass
    indicadores["autorizacoes"] = autorizacoes
    return indicadores


def contar_pendencias_criadora(criadora_id):
    """Poucos itens para a caixa “Precisa de você”."""
    with conexao() as conn:
        pedidos = conn.execute(
            "SELECT COUNT(*) AS total FROM pedido_acao"
            " WHERE criadora_id = ? AND status = 'aberto' AND origem = 'operador'",
            (criadora_id,),
        ).fetchone()["total"]
        aprovacoes = conn.execute(
            "SELECT COUNT(*) AS total FROM acao_remocao"
            " WHERE criadora_id = ? AND status = 'a_enviar'"
            " AND aprovacao_status = 'pendente'",
            (criadora_id,),
        ).fetchone()["total"]
    return {
        "mensagens_operador": int(pedidos or 0),
        "aprovacoes": int(aprovacoes or 0),
    }


def marcar_aprovacao_pendente(
    acao_id, autorizacao_id, autorizacao_versao, modo
):
    with conexao() as conn:
        conn.execute(
            "UPDATE acao_remocao SET aprovacao_status = 'pendente',"
            " aprovacao_modo = ?, autorizacao_id = ?, autorizacao_versao = ?"
            " WHERE id = ?",
            (modo or "", autorizacao_id, autorizacao_versao or "", acao_id),
        )


def autorizacoes_para_expiracao(corte_iso, limite=50):
    """Autorizações revogadas/suspensas há mais de N meses com PDF guardado."""
    with conexao() as conn:
        linhas = conn.execute(
            f"SELECT {_AUTORIZACAO_COLUNAS} FROM autorizacao"
            " WHERE status IN ('revogada', 'suspensa')"
            " AND contrato_arquivo != '' AND contrato_excluido_em IS NULL"
            " AND COALESCE(revogada_em, criado_em) < ?"
            " ORDER BY id LIMIT ?",
            (corte_iso, max(1, int(limite))),
        ).fetchall()
    return [_autorizacao_dict(linha) for linha in linhas]


def registrar_exclusao_contrato(autorizacao_id, caminho_exportacao=""):
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            """
            UPDATE autorizacao SET contrato_arquivo = '',
                contrato_excluido_em = ?, exportado_em = ?,
                atualizado_em = ?
            WHERE id = ?
            """,
            (agora, agora, agora, autorizacao_id),
        )
    registrar_evento_autorizacao(
        autorizacao_id,
        (obter_autorizacao(autorizacao_id) or {}).get("criadora_id") or 0,
        "contrato_excluido",
        f"PDF assinado excluído após a retenção; metadados exportados"
        f" para {caminho_exportacao or 'registro interno'}.",
    )


def marcar_aprovacao_automatica(
    acao_id, autorizacao_id, autorizacao_versao, modo
):
    with conexao() as conn:
        conn.execute(
            "UPDATE acao_remocao SET aprovacao_status = 'automatica',"
            " aprovacao_modo = ?, autorizacao_id = ?, autorizacao_versao = ?"
            " WHERE id = ?",
            (modo or "", autorizacao_id, autorizacao_versao or "", acao_id),
        )


# ------------------------------------------------------- onboarding (fase J1)

def obter_onboarding_estado(criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT criadora_id, passo_atual, rascunho_json, concluido_em,"
            " ultima_atividade FROM onboarding_estado WHERE criadora_id = ?",
            (criadora_id,),
        ).fetchone()
    return dict(linha) if linha else None


def salvar_onboarding_estado(criadora_id, passo_atual=None, rascunho=None):
    """Passo em que a criadora parou, para retomar de onde estava."""
    atual = obter_onboarding_estado(criadora_id) or {}
    try:
        passo = int(passo_atual if passo_atual is not None else atual.get("passo_atual") or 1)
    except (TypeError, ValueError):
        passo = 1
    if passo < 1 or passo > 4:
        passo = 1
    dados = rascunho if rascunho is not None else atual.get("rascunho_json") or "{}"
    if not isinstance(dados, str):
        dados = json.dumps(dados, ensure_ascii=False)
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO onboarding_estado
                (criadora_id, passo_atual, rascunho_json, ultima_atividade)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (criadora_id) DO UPDATE SET
                passo_atual = excluded.passo_atual,
                rascunho_json = excluded.rascunho_json,
                ultima_atividade = excluded.ultima_atividade
            """,
            (criadora_id, passo, dados, _agora_utc()),
        )
    return passo


def concluir_onboarding_estado(criadora_id):
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO onboarding_estado
                (criadora_id, passo_atual, concluido_em, ultima_atividade)
            VALUES (?, 4, ?, ?)
            ON CONFLICT (criadora_id) DO UPDATE SET
                concluido_em = excluded.concluido_em,
                ultima_atividade = excluded.ultima_atividade
            """,
            (criadora_id, agora, agora),
        )


def registrar_onboarding_evento(criadora_id, passo, acao):
    """Só a contagem de uso: passo, ação e momento, sem dado pessoal."""
    with conexao() as conn:
        conn.execute(
            "INSERT INTO onboarding_evento (criadora_id, passo, acao)"
            " VALUES (?, ?, ?)",
            (criadora_id, int(passo), (acao or "")[:40]),
        )


def contar_onboarding_eventos(criadora_id):
    with conexao() as conn:
        return {
            linha["acao"]: linha["total"]
            for linha in conn.execute(
                "SELECT acao, COUNT(*) AS total FROM onboarding_evento"
                " WHERE criadora_id = ? GROUP BY acao",
                (criadora_id,),
            ).fetchall()
        }


# --- Consentimentos de imagem e biometria (card V0) -------------------------

_CONSENTIMENTO_COLUNAS = (
    "id, criadora_id, tipo, versao_texto, status, titularidade, metodo,"
    " referencia, registrado_por, em_nome_de, criado_em, atualizado_em,"
    " suspenso_em, revogado_em, apagar_em, apagado_em, apagado_quantidade"
)


def criar_consentimento(
    criadora_id,
    tipo,
    versao_texto,
    metodo,
    referencia="",
    registrado_por=None,
    em_nome_de=0,
):
    """Um consentimento novo, ativo. O histórico anterior nunca é apagado."""
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            f"""
            INSERT INTO consentimento_imagem
                (criadora_id, tipo, versao_texto, status, titularidade, metodo,
                 referencia, registrado_por, em_nome_de, criado_em, atualizado_em)
            VALUES (?, ?, ?, 'ativo', 1, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                int(criadora_id),
                (tipo or "")[:20],
                (versao_texto or "")[:40],
                (metodo or "")[:40],
                (referencia or "")[:200],
                registrado_por or None,
                em_nome_de or None,
                agora,
                agora,
            ),
        )
        return cur.fetchone()["id"]


def consentimento_ativo(criadora_id, tipo):
    with conexao() as conn:
        linha = conn.execute(
            f"SELECT {_CONSENTIMENTO_COLUNAS} FROM consentimento_imagem"
            " WHERE criadora_id = ? AND tipo = ? AND status = 'ativo'"
            " ORDER BY id DESC LIMIT 1",
            (int(criadora_id), (tipo or "")[:20]),
        ).fetchone()
    return dict(linha) if linha else None


def consentimento_mais_recente(criadora_id, tipo):
    with conexao() as conn:
        linha = conn.execute(
            f"SELECT {_CONSENTIMENTO_COLUNAS} FROM consentimento_imagem"
            " WHERE criadora_id = ? AND tipo = ? ORDER BY id DESC LIMIT 1",
            (int(criadora_id), (tipo or "")[:20]),
        ).fetchone()
    return dict(linha) if linha else None


def listar_consentimentos(criadora_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                f"SELECT {_CONSENTIMENTO_COLUNAS} FROM consentimento_imagem"
                " WHERE criadora_id = ? ORDER BY id DESC",
                (int(criadora_id),),
            ).fetchall()
        ]


def atualizar_status_consentimento(consentimento_id, status):
    agora = _agora_utc()
    coluna = {"suspenso": "suspenso_em", "revogado": "revogado_em"}.get(status, "")
    with conexao() as conn:
        if coluna:
            cur = conn.execute(
                f"UPDATE consentimento_imagem SET status = ?, atualizado_em = ?,"
                f" {coluna} = ? WHERE id = ?",
                (status, agora, agora, int(consentimento_id)),
            )
        else:
            cur = conn.execute(
                "UPDATE consentimento_imagem SET status = ?, atualizado_em = ?"
                " WHERE id = ?",
                (status, agora, int(consentimento_id)),
            )
        return cur.rowcount > 0


def agendar_apagamento_consentimento(consentimento_id, quando):
    with conexao() as conn:
        conn.execute(
            "UPDATE consentimento_imagem SET apagar_em = ?, atualizado_em = ?"
            " WHERE id = ?",
            (quando, _agora_utc(), int(consentimento_id)),
        )


def marcar_consentimento_apagado(consentimento_id, quantidade):
    with conexao() as conn:
        conn.execute(
            "UPDATE consentimento_imagem SET apagado_em = ?, apagado_quantidade = ?,"
            " atualizado_em = ? WHERE id = ?",
            (_agora_utc(), int(quantidade), _agora_utc(), int(consentimento_id)),
        )


def consentimentos_para_apagar(agora):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                f"SELECT {_CONSENTIMENTO_COLUNAS} FROM consentimento_imagem"
                " WHERE status = 'revogado' AND apagado_em IS NULL"
                " AND apagar_em IS NOT NULL AND apagar_em <> ''"
                " AND apagar_em <= ? ORDER BY id",
                (agora,),
            ).fetchall()
        ]


def registrar_evento_consentimento(
    consentimento_id,
    criadora_id,
    tipo,
    evento,
    detalhe="",
    ator_user_id=None,
    em_nome_de=None,
):
    """Trilha do consentimento: só metadados, nunca o conteúdo apagado."""
    with conexao() as conn:
        conn.execute(
            "INSERT INTO consentimento_evento"
            " (consentimento_id, criadora_id, tipo, evento, detalhe,"
            "  ator_user_id, em_nome_de, criado_em)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                int(consentimento_id or 0),
                int(criadora_id),
                (tipo or "")[:20],
                (evento or "")[:40],
                (detalhe or "")[:500],
                ator_user_id or None,
                em_nome_de or None,
                _agora_utc(),
            ),
        )


def listar_eventos_consentimento(criadora_id, limite=100):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT e.id, e.consentimento_id, e.criadora_id, e.tipo,"
                " e.evento, e.detalhe, e.criado_em,"
                " COALESCE(u.public_name, u.username) AS ator_label"
                " FROM consentimento_evento e"
                " LEFT JOIN users u ON u.id = e.ator_user_id"
                " WHERE e.criadora_id = ?"
                " ORDER BY e.id DESC LIMIT ?",
                (int(criadora_id), max(1, int(limite))),
            ).fetchall()
        ]


def contar_dados_derivados(criadora_id, tipo=None):
    sql = (
        "SELECT COUNT(*) AS total FROM dado_derivado_imagem WHERE criadora_id = ?"
    )
    parametros = [int(criadora_id)]
    if tipo:
        sql += " AND tipo = ?"
        parametros.append(tipo)
    with conexao() as conn:
        total = int(conn.execute(sql, parametros).fetchone()["total"] or 0)
    if not tipo or tipo == "imagem":
        total += int(contar_referencias_imagem(criadora_id)["total"])
    if tipo == "biometria":
        total += int(contar_referencias_rosto(criadora_id)["total"])
    return total


def adicionar_dado_derivado(criadora_id, tipo, referencia, valor):
    """Guarda só hash/vetor. A foto e o quadro nunca entram no banco."""
    with conexao() as conn:
        conn.execute(
            "INSERT INTO dado_derivado_imagem"
            " (criadora_id, tipo, referencia, valor, criado_em)"
            " VALUES (?, ?, ?, ?, ?)",
            (
                int(criadora_id),
                (tipo or "")[:20],
                (referencia or "")[:200],
                (valor or "")[:200],
                _agora_utc(),
            ),
        )


def apagar_dados_derivados(criadora_id, tipo=None):
    """Apaga hashes/vetores e devolve quantos saíram, para o comprovante."""
    sql = "SELECT COUNT(*) AS total FROM dado_derivado_imagem WHERE criadora_id = ?"
    remocao = "DELETE FROM dado_derivado_imagem WHERE criadora_id = ?"
    parametros = [int(criadora_id)]
    if tipo:
        sql += " AND tipo = ?"
        remocao += " AND tipo = ?"
        parametros.append(tipo)
    with conexao() as conn:
        total = int(conn.execute(sql, parametros).fetchone()["total"] or 0)
        conn.execute(remocao, parametros)
    if not tipo or tipo == "imagem":
        total += apagar_referencias_criadora(criadora_id)
        total += apagar_candidato_imagens_criadora(criadora_id)
    if tipo == "biometria":
        total += apagar_referencias_rosto(criadora_id)
        total += limpar_notas_rosto(criadora_id)
        cancelar_rosto_jobs(criadora_id)
    return total


def registrar_apagamento_consentimento(
    criadora_id, tipo, quantidade, ator_user_id=None, em_nome_de=0, detalhe=""
):
    with conexao() as conn:
        conn.execute(
            "INSERT INTO consentimento_apagamento"
            " (criadora_id, tipo, quantidade, detalhe, ator_user_id, em_nome_de,"
            "  criado_em) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                int(criadora_id),
                (tipo or "")[:20],
                int(quantidade or 0),
                (detalhe or "")[:200],
                ator_user_id or None,
                em_nome_de or None,
                _agora_utc(),
            ),
        )


def listar_apagamentos_consentimento(criadora_id):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT id, criadora_id, tipo, quantidade, detalhe, criado_em"
                " FROM consentimento_apagamento WHERE criadora_id = ?"
                " ORDER BY id DESC",
                (int(criadora_id),),
            ).fetchall()
        ]


def enfileirar_job_imagem(criadora_id, tipo, referencia=""):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            "INSERT INTO job_imagem"
            " (criadora_id, tipo, referencia, status, criado_em, atualizado_em)"
            " VALUES (?, ?, ?, 'pendente', ?, ?) RETURNING id",
            (int(criadora_id), (tipo or "")[:20], (referencia or "")[:200], agora, agora),
        )
        return cur.fetchone()["id"]


def cancelar_jobs_imagem(criadora_id, tipo=None):
    sql = (
        "UPDATE job_imagem SET status = 'cancelado', atualizado_em = ?"
        " WHERE criadora_id = ? AND status = 'pendente'"
    )
    parametros = [_agora_utc(), int(criadora_id)]
    if tipo:
        sql += " AND tipo = ?"
        parametros.append(tipo)
    with conexao() as conn:
        return conn.execute(sql, parametros).rowcount


def listar_jobs_imagem(criadora_id, status=None):
    sql = (
        "SELECT id, criadora_id, tipo, referencia, status, criado_em, atualizado_em"
        " FROM job_imagem WHERE criadora_id = ?"
    )
    parametros = [int(criadora_id)]
    if status:
        sql += " AND status = ?"
        parametros.append(status)
    sql += " ORDER BY id"
    with conexao() as conn:
        return [dict(linha) for linha in conn.execute(sql, parametros).fetchall()]


# --- Base de referência da criadora (card V1) -------------------------------

_COLUNAS_REFERENCIA = (
    "id, criadora_id, origem, tipo, midia_origem, hashes, criado_em, ativo,"
    " consentimento_id"
)
_COLUNAS_JOB_REFERENCIA = (
    "id, criadora_id, tipo, origem, token, status, total, mensagem,"
    " criado_em, atualizado_em, iniciado_em, concluido_em"
)


def criar_referencia_imagem(
    criadora_id,
    *,
    origem,
    tipo,
    midia_origem,
    hashes,
    impressao,
    miniatura="",
    consentimento_id=None,
):
    """Grava hashes e, na foto pública, a prévia; None se a dedup barrar."""
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO referencia_imagem
                (criadora_id, origem, tipo, midia_origem, hashes, impressao,
                 miniatura, criado_em, ativo, consentimento_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT (criadora_id, tipo, midia_origem, impressao)
            DO NOTHING
            RETURNING id
            """,
            (
                int(criadora_id),
                (origem or "")[:40],
                (tipo or "foto")[:20],
                (midia_origem or "")[:200],
                _valor_json(hashes or {}),
                (impressao or "")[:40],
                miniatura or "",
                _agora_utc(),
                consentimento_id or None,
            ),
        )
        registro = cur.fetchone()
        return registro["id"] if registro else None


def listar_referencias_imagem(criadora_id, incluir_inativas=False, limite=200):
    sql = (
        f"SELECT {_COLUNAS_REFERENCIA} FROM referencia_imagem"
        " WHERE criadora_id = ?"
    )
    if not incluir_inativas:
        sql += " AND ativo = 1"
    sql += " ORDER BY id DESC LIMIT ?"
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                sql, (int(criadora_id), max(1, int(limite)))
            ).fetchall()
        ]


def atualizar_miniatura_referencia(criadora_id, *, tipo, midia_origem, impressao, miniatura):
    """Preenche a prévia de uma linha que já existia sem ela (D136).

    A dedup impede reimportar a foto pública; reler o perfil só renova a prévia
    das linhas antigas que nunca tiveram uma. Devolve True quando atualizou.
    """
    if not miniatura:
        return False
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE referencia_imagem SET miniatura = ?"
            " WHERE criadora_id = ? AND tipo = ? AND midia_origem = ?"
            " AND impressao = ? AND (miniatura IS NULL OR miniatura = '')",
            (
                miniatura,
                int(criadora_id),
                (tipo or "foto")[:20],
                (midia_origem or "")[:200],
                (impressao or "")[:40],
            ),
        )
        return cur.rowcount > 0


def listar_miniaturas_referencia(criadora_id, limite=60):
    """Prévias das fotos públicas guardadas, por id de referência.

    Só elas têm prévia; por isso a consulta separada: a listagem geral não
    carrega imagem e continua leve.
    """
    with conexao() as conn:
        linhas = conn.execute(
            "SELECT id, miniatura FROM referencia_imagem"
            " WHERE criadora_id = ? AND ativo = 1 AND miniatura <> ''"
            " ORDER BY id DESC LIMIT ?",
            (int(criadora_id), max(1, int(limite))),
        ).fetchall()
    return {int(linha["id"]): str(linha["miniatura"] or "") for linha in linhas}


def contar_referencias_imagem(criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   SUM(CASE WHEN tipo = 'foto' THEN 1 ELSE 0 END) AS fotos,
                   SUM(CASE WHEN tipo = 'quadro_video' THEN 1 ELSE 0 END) AS quadros,
                   SUM(CASE WHEN ativo = 1 THEN 1 ELSE 0 END) AS ativos
            FROM referencia_imagem WHERE criadora_id = ?
            """,
            (int(criadora_id),),
        ).fetchone()
        videos = conn.execute(
            "SELECT COUNT(DISTINCT midia_origem) AS total FROM referencia_imagem"
            " WHERE criadora_id = ? AND tipo = 'quadro_video'"
            " AND midia_origem <> ''",
            (int(criadora_id),),
        ).fetchone()
    resumo = dict(linha) if linha else {}
    total_videos = dict(videos) if videos else {}
    return {
        "total": int(resumo.get("total") or 0),
        "fotos": int(resumo.get("fotos") or 0),
        "quadros": int(resumo.get("quadros") or 0),
        "videos": int(total_videos.get("total") or 0),
        "ativos": int(resumo.get("ativos") or 0),
    }


def contar_referencias_por_origem(criadora_id, origem):
    """Quantas linhas da base vieram de uma origem (sem olhar o tipo)."""
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(*) AS total FROM referencia_imagem"
            " WHERE criadora_id = ? AND origem = ?",
            (int(criadora_id), (origem or "")[:40]),
        ).fetchone()
    resumo = dict(linha) if linha else {}
    return int(resumo.get("total") or 0)


def referencia_por_midia(criadora_id, midia_origem):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT id FROM referencia_imagem"
            " WHERE criadora_id = ? AND midia_origem = ? LIMIT 1",
            (int(criadora_id), (midia_origem or "")[:200]),
        ).fetchone()
    return dict(linha) if linha else None


def desativar_referencia_imagem(referencia_id, criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE referencia_imagem SET ativo = 0"
            " WHERE id = ? AND criadora_id = ?",
            (int(referencia_id), int(criadora_id)),
        )
        return cur.rowcount > 0


def apagar_referencia_imagem(referencia_id, criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM referencia_imagem WHERE id = ? AND criadora_id = ?",
            (int(referencia_id), int(criadora_id)),
        )
        return cur.rowcount > 0


def apagar_referencias_criadora(criadora_id):
    """Apaga os hashes da imagem e devolve quantos saíram."""
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM referencia_imagem WHERE criadora_id = ?",
            (int(criadora_id),),
        )
        return int(cur.rowcount or 0)


# --- Imagens dos candidatos (card V2) ---------------------------------------

_COLUNAS_CANDIDATO_IMAGEM = (
    "id, candidato_id, criadora_id, origem, hashes, largura, altura, estado,"
    " motivo, provedor, duracao_ms, coletado_em"
)
_COLUNAS_CANDIDATO_JOB = (
    "id, candidato_id, criadora_id, provedor, prioridade, estado, tentativas,"
    " mensagem, criado_em, atualizado_em, iniciado_em, concluido_em"
)


def salvar_candidato_imagem(
    candidato_id,
    criadora_id,
    *,
    origem,
    hashes,
    largura,
    altura,
    estado,
    motivo="",
    miniatura=b"",
    provedor="",
    duracao_ms=0,
):
    """Guarda o resultado da coleta; a prévia legível é a única imagem guardada."""
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO candidato_imagem
                (candidato_id, criadora_id, origem, hashes, largura, altura,
                 estado, motivo, miniatura_borrada, provedor, duracao_ms, coletado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (candidato_id, origem) DO UPDATE SET
                hashes = excluded.hashes,
                largura = excluded.largura,
                altura = excluded.altura,
                estado = excluded.estado,
                motivo = excluded.motivo,
                miniatura_borrada = excluded.miniatura_borrada,
                provedor = excluded.provedor,
                duracao_ms = excluded.duracao_ms,
                coletado_em = excluded.coletado_em
            """,
            (
                int(candidato_id),
                int(criadora_id),
                (origem or "")[:40],
                _valor_json(hashes or {}),
                int(largura or 0),
                int(altura or 0),
                (estado or "erro")[:40],
                (motivo or "")[:400],
                miniatura or b"",
                (provedor or "")[:40],
                max(0, int(duracao_ms or 0)),
                _agora_utc(),
            ),
        )


def obter_candidato_imagem(candidato_id):
    with conexao() as conn:
        linha = conn.execute(
            f"SELECT {_COLUNAS_CANDIDATO_IMAGEM} FROM candidato_imagem"
            " WHERE candidato_id = ? ORDER BY id DESC LIMIT 1",
            (int(candidato_id),),
        ).fetchone()
    return dict(linha) if linha else None


def obter_miniatura_candidato(candidato_id):
    """A prévia legível do candidato, para a tela de revisão (V5).

    A coluna continua se chamando `miniatura_borrada` para não exigir migração
    nas bases que já existem.
    """
    with conexao() as conn:
        linha = conn.execute(
            "SELECT miniatura_borrada FROM candidato_imagem"
            " WHERE candidato_id = ? AND estado = 'ok' ORDER BY id DESC LIMIT 1",
            (int(candidato_id),),
        ).fetchone()
    return bytes(linha["miniatura_borrada"] or b"") if linha else b""


def candidatos_com_miniatura(candidato_ids) -> set[int]:
    """Quais candidatos já têm prévia guardada, numa consulta só."""
    ids = sorted({int(item) for item in candidato_ids or () if item})
    if not ids:
        return set()
    marcadores = ", ".join("?" for _ in ids)
    with conexao() as conn:
        linhas = conn.execute(
            "SELECT DISTINCT candidato_id FROM candidato_imagem"
            f" WHERE candidato_id IN ({marcadores}) AND estado = 'ok'"
            " AND miniatura_borrada IS NOT NULL",
            tuple(ids),
        ).fetchall()
    return {int(linha["candidato_id"]) for linha in linhas}


def contar_candidato_imagens(criadora_id):
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT estado, origem, provedor, COUNT(*) AS total,
                   COALESCE(AVG(duracao_ms), 0) AS media_ms
            FROM candidato_imagem WHERE criadora_id = ?
            GROUP BY estado, origem, provedor
            """,
            (int(criadora_id),),
        ).fetchall()
    por_estado: dict[str, int] = {}
    por_origem: dict[str, int] = {}
    por_provedor: dict[str, int] = {}
    total = 0
    soma_tempo = 0.0
    for linha in linhas:
        quantidade = int(linha["total"] or 0)
        total += quantidade
        estado = str(linha["estado"] or "")
        por_estado[estado] = por_estado.get(estado, 0) + quantidade
        if estado == "ok" and linha["origem"]:
            origem = str(linha["origem"])
            por_origem[origem] = por_origem.get(origem, 0) + quantidade
        provedor = str(linha["provedor"] or "")
        if provedor:
            por_provedor[provedor] = por_provedor.get(provedor, 0) + quantidade
        soma_tempo += float(linha["media_ms"] or 0) * quantidade
    return {
        "total": total,
        "por_estado": por_estado,
        "por_origem": por_origem,
        "por_provedor": por_provedor,
        "tempo_medio_ms": int(soma_tempo / total) if total else 0,
    }


def contar_candidatos_sem_imagem(criadora_id):
    """Resultados da criadora que ainda não têm imagem coletada."""
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT COUNT(*) AS total FROM search_candidates c
            WHERE c.user_id = ? AND c.status <> 'official'
              AND NOT EXISTS (
                  SELECT 1 FROM candidato_imagem i
                  WHERE i.candidato_id = c.id AND i.estado = 'ok'
              )
            """,
            (int(criadora_id),),
        ).fetchone()
    return int((dict(linha).get("total") if linha else 0) or 0)


def criar_candidato_imagem_job(candidato_id, criadora_id, provedor="", prioridade=50):
    """Cria um job por candidato (a dedup evita repetir a mesma imagem)."""
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO candidato_imagem_job
                (candidato_id, criadora_id, provedor, prioridade, estado,
                 criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, 'pendente', ?, ?)
            ON CONFLICT (candidato_id) DO NOTHING
            RETURNING id
            """,
            (
                int(candidato_id),
                int(criadora_id),
                (provedor or "")[:40],
                int(prioridade or 50),
                agora,
                agora,
            ),
        )
        registro = cur.fetchone()
    return 1 if registro else 0


def reservar_candidato_imagem_job(criadora_id=None):
    """Troca um job pendente por 'processando' antes de rodar (reserva atômica)."""
    agora = _agora_utc()
    filtro = "estado = 'pendente'"
    parametros: list = []
    if criadora_id is not None:
        filtro += " AND criadora_id = ?"
        parametros.append(int(criadora_id))
    with conexao() as conn:
        if usando_postgresql():
            sql = (
                "UPDATE candidato_imagem_job SET estado = 'processando',"
                " tentativas = tentativas + 1, atualizado_em = ?, iniciado_em = ?"
                f" WHERE id = (SELECT id FROM candidato_imagem_job WHERE {filtro}"
                " ORDER BY prioridade, id LIMIT 1 FOR UPDATE SKIP LOCKED)"
                f" RETURNING {_COLUNAS_CANDIDATO_JOB}"
            )
        else:
            sql = (
                "UPDATE candidato_imagem_job SET estado = 'processando',"
                " tentativas = tentativas + 1, atualizado_em = ?, iniciado_em = ?"
                f" WHERE id = (SELECT id FROM candidato_imagem_job WHERE {filtro}"
                " ORDER BY prioridade, id LIMIT 1)"
                f" RETURNING {_COLUNAS_CANDIDATO_JOB}"
            )
        cur = conn.execute(sql, [agora, agora, *parametros])
        linha = cur.fetchone()
    return dict(linha) if linha else None


def concluir_candidato_imagem_job(job_id, *, estado, mensagem=""):
    with conexao() as conn:
        conn.execute(
            "UPDATE candidato_imagem_job SET estado = ?, mensagem = ?,"
            " atualizado_em = ?, concluido_em = ? WHERE id = ?",
            (
                (estado or "concluido")[:40],
                (mensagem or "")[:400],
                _agora_utc(),
                _agora_utc(),
                int(job_id),
            ),
        )


def falhar_candidato_imagem_job(job_id, mensagem=""):
    concluir_candidato_imagem_job(job_id, estado="erro", mensagem=mensagem)


def contar_candidato_imagem_jobs(criadora_id):
    with conexao() as conn:
        linhas = conn.execute(
            "SELECT estado, COUNT(*) AS total FROM candidato_imagem_job"
            " WHERE criadora_id = ? GROUP BY estado",
            (int(criadora_id),),
        ).fetchall()
    return {str(linha["estado"]): int(linha["total"] or 0) for linha in linhas}


def cancelar_candidato_imagem_jobs(criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE candidato_imagem_job SET estado = 'cancelado', atualizado_em = ?"
            " WHERE criadora_id = ? AND estado = 'pendente'",
            (_agora_utc(), int(criadora_id)),
        )
        return int(cur.rowcount or 0)


def apagar_candidato_imagens_criadora(criadora_id):
    """Apaga hashes, prévias, faixas e jobs (sem conteúdo)."""
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(*) AS total FROM candidato_imagem WHERE criadora_id = ?",
            (int(criadora_id),),
        ).fetchone()
        total = int((dict(linha).get("total") if linha else 0) or 0)
        conn.execute(
            "DELETE FROM candidato_imagem WHERE criadora_id = ?", (int(criadora_id),)
        )
        conn.execute(
            "DELETE FROM candidato_imagem_job WHERE criadora_id = ?",
            (int(criadora_id),),
        )
        conn.execute(
            "DELETE FROM avaliacao_candidato WHERE criadora_id = ?",
            (int(criadora_id),),
        )
        conn.execute(
            "DELETE FROM rosto_job WHERE criadora_id = ?", (int(criadora_id),)
        )
        conn.execute(
            "DELETE FROM rejeicao_hash WHERE criadora_id = ?", (int(criadora_id),)
        )
        conn.execute(
            "DELETE FROM hash_vazado_confirmado WHERE criadora_id = ?",
            (int(criadora_id),),
        )
    return total


# --- Validação por imagem (card V3) e revisão com imagem (V5) ----------------

_COLUNAS_AVALIACAO = (
    "a.id, a.candidato_id, a.criadora_id, a.nota_texto, a.nota_imagem,"
    " a.nota_rosto, a.n_rostos, a.nota_final, a.faixa, a.concordancia,"
    " a.referencia_id, a.hash_tipo, a.motivos_json, a.explicacao,"
    " a.modo_sombra, a.amostra_auditoria, a.decisao_maquina,"
    " a.decisao_humana, a.decidido_por, a.decidido_em, a.avaliado_em,"
    " a.atualizado_em"
)
_COLUNAS_AVALIACAO_LISTA = (
    _COLUNAS_AVALIACAO
    + ", c.url, c.title, c.source, c.snippet, c.status, c.chave_grupo,"
    " c.dominio, c.thumbnail, c.created_at"
)


def _avaliacao_dict(linha):
    if linha is None:
        return None
    item = dict(linha)
    motivos = item.get("motivos_json")
    if isinstance(motivos, str):
        try:
            motivos = json.loads(motivos or "[]")
        except (TypeError, ValueError):
            motivos = []
    item["motivos"] = [str(valor) for valor in motivos or []]
    item["modo_sombra"] = bool(item.get("modo_sombra"))
    item["amostra_auditoria"] = bool(item.get("amostra_auditoria"))
    return item


def salvar_avaliacao_candidato(
    candidato_id,
    criadora_id,
    *,
    nota_texto=0,
    nota_imagem=None,
    nota_rosto=None,
    n_rostos=0,
    nota_final=0,
    faixa="sem_imagem",
    concordancia=0,
    referencia_id=None,
    hash_tipo="",
    motivos=(),
    explicacao="",
    modo_sombra=True,
    amostra_auditoria=False,
    decisao_maquina="",
):
    """Grava a decisão da máquina; a decisão humana existente é preservada."""
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO avaliacao_candidato
                (candidato_id, criadora_id, nota_texto, nota_imagem, nota_rosto,
                 n_rostos, nota_final, faixa, concordancia, referencia_id,
                 hash_tipo, motivos_json, explicacao, modo_sombra,
                 amostra_auditoria, decisao_maquina, avaliado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (candidato_id) DO UPDATE SET
                criadora_id = excluded.criadora_id,
                nota_texto = excluded.nota_texto,
                nota_imagem = excluded.nota_imagem,
                nota_rosto = COALESCE(excluded.nota_rosto, avaliacao_candidato.nota_rosto),
                n_rostos = CASE WHEN excluded.n_rostos > 0
                                THEN excluded.n_rostos
                                ELSE avaliacao_candidato.n_rostos END,
                nota_final = excluded.nota_final,
                faixa = excluded.faixa,
                concordancia = excluded.concordancia,
                referencia_id = excluded.referencia_id,
                hash_tipo = excluded.hash_tipo,
                motivos_json = excluded.motivos_json,
                explicacao = excluded.explicacao,
                modo_sombra = excluded.modo_sombra,
                amostra_auditoria = excluded.amostra_auditoria,
                decisao_maquina = excluded.decisao_maquina,
                avaliado_em = excluded.avaliado_em,
                atualizado_em = excluded.atualizado_em
            """,
            (
                int(candidato_id),
                int(criadora_id),
                max(0, min(100, int(nota_texto or 0))),
                None if nota_imagem is None else max(0, min(100, int(nota_imagem))),
                None if nota_rosto is None else max(0, min(100, int(nota_rosto))),
                max(0, int(n_rostos or 0)),
                max(0, min(100, int(nota_final or 0))),
                (faixa or "sem_imagem")[:20],
                max(0, int(concordancia or 0)),
                referencia_id or None,
                (hash_tipo or "")[:20],
                _valor_json(list(motivos or [])),
                (explicacao or "")[:300],
                1 if modo_sombra else 0,
                1 if amostra_auditoria else 0,
                (decisao_maquina or faixa or "")[:30],
                agora,
                agora,
            ),
        )


def obter_avaliacao_candidato(candidato_id, criadora_id=None):
    sql = (
        f"SELECT {_COLUNAS_AVALIACAO_LISTA}"
        " FROM avaliacao_candidato a"
        " JOIN search_candidates c ON c.id = a.candidato_id"
        " AND c.user_id = a.criadora_id"
        " WHERE a.candidato_id = ?"
    )
    parametros = [int(candidato_id)]
    if criadora_id is not None:
        sql += " AND a.criadora_id = ?"
        parametros.append(int(criadora_id))
    with conexao() as conn:
        linha = conn.execute(sql, parametros).fetchone()
    return _avaliacao_dict(linha)


def listar_avaliacoes_criadora(criadora_id, faixa=None, limite=500):
    """Avaliações da criadora com os dados do candidato, para as telas."""
    sql = (
        f"SELECT {_COLUNAS_AVALIACAO_LISTA}"
        " FROM avaliacao_candidato a"
        " JOIN search_candidates c ON c.id = a.candidato_id"
        " AND c.user_id = a.criadora_id"
        " WHERE a.criadora_id = ?"
    )
    parametros = [int(criadora_id)]
    if faixa:
        sql += " AND a.faixa = ?"
        parametros.append(faixa)
    sql += " ORDER BY a.nota_final DESC, a.id DESC LIMIT ?"
    parametros.append(max(1, int(limite)))
    with conexao() as conn:
        linhas = conn.execute(sql, parametros).fetchall()
    return [_avaliacao_dict(linha) for linha in linhas]


def contar_avaliacoes_criadora(criadora_id):
    with conexao() as conn:
        linhas = conn.execute(
            "SELECT faixa, COUNT(*) AS total FROM avaliacao_candidato"
            " WHERE criadora_id = ? GROUP BY faixa",
            (int(criadora_id),),
        ).fetchall()
    return {str(linha["faixa"]): int(linha["total"] or 0) for linha in linhas}


def listar_amostra_auditoria(criadora_id, limite=50):
    """Itens sorteados para o humano conferir os erros da máquina."""
    sql = (
        f"SELECT {_COLUNAS_AVALIACAO_LISTA}"
        " FROM avaliacao_candidato a"
        " JOIN search_candidates c ON c.id = a.candidato_id"
        " AND c.user_id = a.criadora_id"
        " WHERE a.criadora_id = ? AND a.amostra_auditoria = 1"
        " ORDER BY a.faixa, a.id DESC LIMIT ?"
    )
    with conexao() as conn:
        linhas = conn.execute(sql, (int(criadora_id), max(1, int(limite)))).fetchall()
    return [_avaliacao_dict(linha) for linha in linhas]


def atualizar_faixa_avaliacao(candidato_id, criadora_id, faixa):
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE avaliacao_candidato SET faixa = ?, atualizado_em = ?"
            " WHERE candidato_id = ? AND criadora_id = ?",
            ((faixa or "")[:20], _agora_utc(), int(candidato_id), int(criadora_id)),
        )
        return cur.rowcount > 0


def atualizar_faixa_por_grupo(criadora_id, chave_grupo, faixa):
    """Reclassifica de uma vez todos os itens do mesmo álbum/grupo."""
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE avaliacao_candidato SET faixa = ?, atualizado_em = ?"
            " WHERE criadora_id = ? AND candidato_id IN ("
            "   SELECT id FROM search_candidates"
            "   WHERE user_id = ? AND chave_grupo = ?"
            " )",
            (
                (faixa or "")[:20],
                _agora_utc(),
                int(criadora_id),
                int(criadora_id),
                (chave_grupo or "")[:120],
            ),
        )
        return int(cur.rowcount or 0)


def listar_ignorados_por_seguranca(criadora_id, limite=50):
    """Só o operador vê: itens interrompidos por sinal de conteúdo com menores."""
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT i.candidato_id, i.motivo, i.coletado_em, c.title, c.url,"
                " c.dominio FROM candidato_imagem i"
                " JOIN search_candidates c ON c.id = i.candidato_id"
                " AND c.user_id = i.criadora_id"
                " WHERE i.criadora_id = ? AND i.estado = 'ignorada_por_seguranca'"
                " ORDER BY i.id DESC LIMIT ?",
                (int(criadora_id), max(1, int(limite))),
            ).fetchall()
        ]


def atualizar_nota_rosto(candidato_id, criadora_id, nota, n_rostos=0):
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE avaliacao_candidato SET nota_rosto = ?, n_rostos = ?,"
            " atualizado_em = ? WHERE candidato_id = ? AND criadora_id = ?",
            (
                None if nota is None else max(0, min(100, int(nota))),
                max(0, int(n_rostos or 0)),
                _agora_utc(),
                int(candidato_id),
                int(criadora_id),
            ),
        )
        return cur.rowcount > 0


def definir_decisao_humana(
    candidato_id, criadora_id, decisao, autor_id=None, faixa=None
):
    sql = (
        "UPDATE avaliacao_candidato SET decisao_humana = ?, decidido_por = ?,"
        " decidido_em = ?, atualizado_em = ?"
    )
    parametros = [
        (decisao or "")[:30],
        autor_id or None,
        _agora_utc(),
        _agora_utc(),
    ]
    if faixa:
        sql += ", faixa = ?"
        parametros.append((faixa or "")[:20])
    sql += " WHERE candidato_id = ? AND criadora_id = ?"
    parametros.extend([int(candidato_id), int(criadora_id)])
    with conexao() as conn:
        cur = conn.execute(sql, parametros)
        return cur.rowcount > 0


def adicionar_rejeicoes_hash(criadora_id, hashes, candidato_id=None, origem=""):
    """Guarda só hashes de um resultado confirmado como outra pessoa."""
    if isinstance(hashes, str):
        try:
            hashes = json.loads(hashes or "{}")
        except (TypeError, ValueError):
            hashes = {}
    criados = []
    with conexao() as conn:
        for tipo in ("phash", "dhash", "whash"):
            valores = hashes.get(tipo) or []
            if isinstance(valores, str):
                valores = [valores]
            for valor in valores[:5]:
                registro = conn.execute(
                    "INSERT INTO rejeicao_hash"
                    " (criadora_id, tipo_hash, valor, origem, candidato_id, criado_em)"
                    " VALUES (?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (criadora_id, tipo_hash, valor) DO NOTHING"
                    " RETURNING id",
                    (
                        int(criadora_id),
                        tipo,
                        str(valor)[:40],
                        (origem or "revisao")[:40],
                        candidato_id or None,
                        _agora_utc(),
                    ),
                ).fetchone()
                if registro:
                    criados.append(int(registro["id"]))
    return criados


def listar_rejeicoes_hash(criadora_id, limite=300):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT id, criadora_id, tipo_hash, valor, origem, candidato_id,"
                " criado_em FROM rejeicao_hash WHERE criadora_id = ?"
                " ORDER BY id DESC LIMIT ?",
                (int(criadora_id), max(1, int(limite))),
            ).fetchall()
        ]


def remover_rejeicoes_hash(ids, criadora_id):
    ids = [int(item) for item in ids or [] if str(item).strip().isdigit()]
    if not ids:
        return 0
    marcadores = ", ".join("?" for _ in ids)
    with conexao() as conn:
        cur = conn.execute(
            f"DELETE FROM rejeicao_hash WHERE criadora_id = ? AND id IN ({marcadores})",
            [int(criadora_id), *ids],
        )
        return int(cur.rowcount or 0)


def adicionar_hashes_vazados_confirmados(criadora_id, hashes, candidato_id=None):
    """Hashe do vazamento confirmado: alimenta o monitor de reupload."""
    if isinstance(hashes, str):
        try:
            hashes = json.loads(hashes or "{}")
        except (TypeError, ValueError):
            hashes = {}
    with conexao() as conn:
        for tipo in ("phash", "dhash", "whash"):
            valores = hashes.get(tipo) or []
            if isinstance(valores, str):
                valores = [valores]
            for valor in valores[:5]:
                conn.execute(
                    "INSERT INTO hash_vazado_confirmado"
                    " (criadora_id, tipo_hash, valor, candidato_id, origem, criado_em)"
                    " VALUES (?, ?, ?, ?, 'revisao', ?)"
                    " ON CONFLICT (criadora_id, tipo_hash, valor) DO NOTHING",
                    (
                        int(criadora_id),
                        tipo,
                        str(valor)[:40],
                        candidato_id or None,
                        _agora_utc(),
                    ),
                )


def remover_hashes_vazados_do_candidato(candidato_id, criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM hash_vazado_confirmado"
            " WHERE candidato_id = ? AND criadora_id = ?",
            (int(candidato_id), int(criadora_id)),
        )
        return int(cur.rowcount or 0)


def listar_hashes_vazados_confirmados(criadora_id, limite=500):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT id, criadora_id, tipo_hash, valor, candidato_id, criado_em"
                " FROM hash_vazado_confirmado WHERE criadora_id = ?"
                " ORDER BY id DESC LIMIT ?",
                (int(criadora_id), max(1, int(limite))),
            ).fetchall()
        ]


# --- Rosto (card V4) ---------------------------------------------------------


def salvar_referencia_rosto(
    criadora_id,
    embedding,
    *,
    dimensao=0,
    qualidade=0,
    pose="nao_informada",
    origem="",
    consentimento_id=None,
):
    """O embedding já chega criptografado; o vetor em claro não passa daqui."""
    with conexao() as conn:
        cur = conn.execute(
            "INSERT INTO referencia_rosto"
            " (criadora_id, embedding, dimensao, qualidade, pose, origem,"
            "  consentimento_id, ativo, criado_em)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)"
            " RETURNING id",
            (
                int(criadora_id),
                embedding,
                max(0, int(dimensao or 0)),
                max(0, min(100, int(qualidade or 0))),
                (pose or "nao_informada")[:30],
                (origem or "")[:40],
                consentimento_id or None,
                _agora_utc(),
            ),
        )
        return int(cur.fetchone()["id"])


def listar_referencias_rosto(criadora_id, limite=200):
    """Uso interno do processo de comparação; nunca expor numa tela."""
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT id, criadora_id, embedding, dimensao, qualidade, pose,"
                " origem, consentimento_id, ativo, criado_em"
                " FROM referencia_rosto WHERE criadora_id = ? AND ativo = 1"
                " ORDER BY id DESC LIMIT ?",
                (int(criadora_id), max(1, int(limite))),
            ).fetchall()
        ]


def contar_referencias_rosto(criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(*) AS total, MAX(criado_em) AS ultima"
            " FROM referencia_rosto WHERE criadora_id = ? AND ativo = 1",
            (int(criadora_id),),
        ).fetchone()
    dados = dict(linha) if linha else {}
    return {
        "total": int(dados.get("total") or 0),
        "ultima": dados.get("ultima") or "",
    }


def apagar_referencias_rosto(criadora_id):
    """Apaga os embeddings faciais e devolve quantos saíram (comprovante)."""
    with conexao() as conn:
        cur = conn.execute(
            "DELETE FROM referencia_rosto WHERE criadora_id = ?", (int(criadora_id),)
        )
        return int(cur.rowcount or 0)


def limpar_notas_rosto(criadora_id):
    """A nota de rosto some junto com o consentimento de biometria."""
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE avaliacao_candidato SET nota_rosto = NULL, n_rostos = 0,"
            " atualizado_em = ? WHERE criadora_id = ? AND nota_rosto IS NOT NULL",
            (_agora_utc(), int(criadora_id)),
        )
        return int(cur.rowcount or 0)


def contar_notas_rosto(criadora_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(*) AS total,"
            " COALESCE(SUM(CASE WHEN n_rostos > 0 THEN 1 ELSE 0 END), 0) AS com_rosto"
            " FROM avaliacao_candidato WHERE criadora_id = ?"
            " AND nota_rosto IS NOT NULL",
            (int(criadora_id),),
        ).fetchone()
    dados = dict(linha) if linha else {}
    return {
        "total": int(dados.get("total") or 0),
        "com_rosto": int(dados.get("com_rosto") or 0),
    }


def criar_rosto_job(candidato_id, criadora_id):
    with conexao() as conn:
        registro = conn.execute(
            "INSERT INTO rosto_job (criadora_id, candidato_id, estado, criado_em,"
            " atualizado_em) VALUES (?, ?, 'pendente', ?, ?)"
            " ON CONFLICT (candidato_id) DO NOTHING RETURNING id",
            (
                int(criadora_id),
                int(candidato_id),
                _agora_utc(),
                _agora_utc(),
            ),
        ).fetchone()
    return int(registro["id"]) if registro else 0


def concluir_rosto_job(candidato_id, estado="concluido", mensagem=""):
    with conexao() as conn:
        conn.execute(
            "UPDATE rosto_job SET estado = ?, mensagem = ?, atualizado_em = ?"
            " WHERE candidato_id = ?",
            ((estado or "")[:30], (mensagem or "")[:300], _agora_utc(), int(candidato_id)),
        )


def cancelar_rosto_jobs(criadora_id):
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE rosto_job SET estado = 'cancelado', atualizado_em = ?"
            " WHERE criadora_id = ? AND estado = 'pendente'",
            (_agora_utc(), int(criadora_id)),
        )
        return int(cur.rowcount or 0)


def criar_referencia_job(
    criadora_id, *, tipo, token="", mensagem="", origem="upload_criadora"
):
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO referencia_job
                (criadora_id, tipo, origem, token, status, mensagem,
                 criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, 'pendente', ?, ?, ?)
            RETURNING id
            """,
            (
                int(criadora_id),
                (tipo or "video")[:20],
                (origem or "")[:40],
                (token or "")[:80],
                (mensagem or "")[:500],
                agora,
                agora,
            ),
        )
        return cur.fetchone()["id"]


def reservar_referencia_job(job_id):
    """Troca 'pendente' por 'processando' de forma atômica."""
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE referencia_job SET status = 'processando', iniciado_em = ?,"
            " atualizado_em = ? WHERE id = ? AND status = 'pendente'",
            (agora, agora, int(job_id)),
        )
        if cur.rowcount == 0:
            return None
        linha = conn.execute(
            f"SELECT {_COLUNAS_JOB_REFERENCIA} FROM referencia_job WHERE id = ?",
            (int(job_id),),
        ).fetchone()
        return dict(linha) if linha else None


def concluir_referencia_job(job_id, *, total=0, mensagem=""):
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            "UPDATE referencia_job SET status = 'concluido', total = ?,"
            " mensagem = ?, concluido_em = ?, atualizado_em = ? WHERE id = ?",
            (int(total or 0), (mensagem or "")[:500], agora, agora, int(job_id)),
        )


def falhar_referencia_job(job_id, mensagem):
    agora = _agora_utc()
    with conexao() as conn:
        conn.execute(
            "UPDATE referencia_job SET status = 'erro', mensagem = ?,"
            " concluido_em = ?, atualizado_em = ? WHERE id = ?",
            ((mensagem or "")[:500], agora, agora, int(job_id)),
        )


def listar_referencia_jobs(criadora_id, limite=10):
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                f"SELECT {_COLUNAS_JOB_REFERENCIA} FROM referencia_job"
                " WHERE criadora_id = ? ORDER BY id DESC LIMIT ?",
                (int(criadora_id), max(1, int(limite))),
            ).fetchall()
        ]


def tem_referencia_job(criadora_id, tipo, status=None):
    """Existe algum job desse tipo? Com ``status``, só desses estados."""
    sql = "SELECT 1 FROM referencia_job WHERE criadora_id = ? AND tipo = ?"
    parametros = [int(criadora_id), (tipo or "")[:20]]
    if status:
        estados = tuple(str(estado) for estado in status)
        sql += " AND status IN (" + ",".join("?" for _ in estados) + ")"
        parametros.extend(estados)
    sql += " LIMIT 1"
    with conexao() as conn:
        return conn.execute(sql, tuple(parametros)).fetchone() is not None


def cancelar_referencia_jobs(criadora_id):
    """Revogar o consentimento cancela os envios que ainda não rodaram."""
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            "UPDATE referencia_job SET status = 'cancelado',"
            " mensagem = 'Cancelado porque o consentimento foi revogado.',"
            " atualizado_em = ?"
            " WHERE criadora_id = ? AND status = 'pendente'",
            (agora, int(criadora_id)),
        )
        return int(cur.rowcount or 0)


def fechar_referencia_jobs_presos(horas=2):
    """Jobs 'processando' de um processo que caiu e pendentes antigos."""
    agora = _agora_utc()
    corte = (
        datetime.now(timezone.utc) - timedelta(hours=max(1, int(horas)))
    ).isoformat()
    with conexao() as conn:
        conn.execute(
            "UPDATE referencia_job SET status = 'erro',"
            " mensagem = 'Interrompido por uma reinicialização. Envie de novo.',"
            " concluido_em = ?, atualizado_em = ?"
            " WHERE status = 'processando'"
            " OR (status = 'pendente' AND criado_em < ?)",
            (agora, agora, corte),
        )


# ------------------------------------------------------- estrategia de busca


def _migrar_estrategia_busca():
    """Tabela das estratégias, vínculo por conta e a estratégia padrão.

    Toda conta sem vínculo passa a apontar para a padrão. A padrão nasce com a
    configuração que a busca já usava, então instalar isto não muda nenhuma
    consulta até o admin editar a estratégia.
    """
    from app.core import estrategias_busca

    pk = (
        "BIGSERIAL PRIMARY KEY"
        if usando_postgresql()
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    with conexao() as conn:
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS estrategia_busca (
                id {pk},
                nome TEXT NOT NULL,
                descricao TEXT NOT NULL DEFAULT '',
                padrao INTEGER NOT NULL DEFAULT 0,
                config_json TEXT NOT NULL DEFAULT '{{}}',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        # Só uma padrão por vez, garantido pelo próprio banco.
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS estrategia_busca_padrao"
            " ON estrategia_busca (padrao) WHERE padrao = 1"
        )
        if usando_postgresql():
            conn.execute(
                "ALTER TABLE users ADD COLUMN IF NOT EXISTS estrategia_busca_id"
                " BIGINT REFERENCES estrategia_busca(id) ON DELETE SET NULL"
            )
        else:
            existentes = {
                coluna["name"] for coluna in conn.execute("PRAGMA table_info(users)")
            }
            if "estrategia_busca_id" not in existentes:
                conn.execute(
                    "ALTER TABLE users ADD COLUMN estrategia_busca_id INTEGER"
                    " REFERENCES estrategia_busca(id) ON DELETE SET NULL"
                )
        padrao = conn.execute(
            "SELECT id FROM estrategia_busca WHERE padrao = 1 ORDER BY id LIMIT 1"
        ).fetchone()
        if not padrao:
            existente = conn.execute(
                "SELECT id FROM estrategia_busca ORDER BY id LIMIT 1"
            ).fetchone()
            if existente:
                conn.execute(
                    "UPDATE estrategia_busca SET padrao = 1 WHERE id = ?",
                    (existente["id"],),
                )
                padrao = existente
            else:
                agora = _agora_utc()
                cur = conn.execute(
                    """
                    INSERT INTO estrategia_busca
                        (nome, descricao, padrao, config_json, criado_em, atualizado_em)
                    VALUES (?, ?, 1, ?, ?, ?)
                    RETURNING id
                    """,
                    (
                        estrategias_busca.PADRAO_NOME,
                        estrategias_busca.PADRAO_DESCRICAO,
                        json.dumps(
                            estrategias_busca.config_padrao(), ensure_ascii=False
                        ),
                        agora,
                        agora,
                    ),
                )
                padrao = cur.fetchone()
        conn.execute(
            "UPDATE users SET estrategia_busca_id = ?"
            " WHERE estrategia_busca_id IS NULL",
            (padrao["id"],),
        )


def _id_estrategia_padrao(conn):
    linha = conn.execute(
        "SELECT id FROM estrategia_busca WHERE padrao = 1 ORDER BY id LIMIT 1"
    ).fetchone()
    return linha["id"] if linha else None


def _vincular_estrategia_padrao_na_conexao(conn, user_id) -> None:
    """Conta nova nasce na estratégia padrão, como pede a regra do produto."""
    padrao = _id_estrategia_padrao(conn)
    if not padrao:
        return
    conn.execute(
        "UPDATE users SET estrategia_busca_id = ?,"
        " estrategia_origem = COALESCE(NULLIF(estrategia_origem, ''),"
        " 'padrao_automatica')"
        " WHERE id = ? AND estrategia_busca_id IS NULL",
        (padrao, user_id),
    )


def _linha_estrategia(linha) -> dict | None:
    if not linha:
        return None
    from app.core import estrategias_busca

    registro = dict(linha)
    config = registro.get("config_json")
    if not isinstance(config, dict):
        try:
            config = json.loads(config or "{}")
        except (TypeError, ValueError):
            config = {}
    registro["config"] = estrategias_busca.normalizar_config(config)
    registro["contas"] = int(registro.get("contas") or 0)
    registro["padrao"] = int(registro.get("padrao") or 0)
    return registro


def listar_estrategias_busca() -> list[dict]:
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT e.id, e.nome, e.descricao, e.padrao, e.config_json,
                   e.criado_em, e.atualizado_em,
                   (SELECT COUNT(*) FROM users u
                    WHERE u.estrategia_busca_id = e.id) AS contas
            FROM estrategia_busca e
            ORDER BY e.padrao DESC, lower(e.nome), e.id
            """
        ).fetchall()
    return [_linha_estrategia(linha) for linha in linhas]


def obter_estrategia_busca(estrategia_id) -> dict | None:
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT e.id, e.nome, e.descricao, e.padrao, e.config_json,
                   e.criado_em, e.atualizado_em,
                   (SELECT COUNT(*) FROM users u
                    WHERE u.estrategia_busca_id = e.id) AS contas
            FROM estrategia_busca e WHERE e.id = ?
            """,
            (int(estrategia_id),),
        ).fetchone()
    return _linha_estrategia(linha)


def estrategia_padrao_busca() -> dict | None:
    with conexao() as conn:
        linha = conn.execute(
            "SELECT id, nome, descricao, padrao, config_json, criado_em, atualizado_em"
            " FROM estrategia_busca WHERE padrao = 1 ORDER BY id LIMIT 1"
        ).fetchone()
    return _linha_estrategia(linha)


def resolver_estrategia_busca(user_id=None) -> dict:
    """Estratégia da conta; sem vínculo, a padrão; sem tabela, a de fábrica."""
    from app.core import estrategias_busca

    try:
        with conexao() as conn:
            linha = None
            if user_id:
                linha = conn.execute(
                    """
                    SELECT e.id, e.nome, e.descricao, e.padrao, e.config_json,
                           e.criado_em, e.atualizado_em
                    FROM users u
                    JOIN estrategia_busca e ON e.id = u.estrategia_busca_id
                    WHERE u.id = ?
                    """,
                    (int(user_id),),
                ).fetchone()
            if not linha:
                linha = conn.execute(
                    "SELECT id, nome, descricao, padrao, config_json, criado_em,"
                    " atualizado_em FROM estrategia_busca"
                    " WHERE padrao = 1 ORDER BY id LIMIT 1"
                ).fetchone()
        registro = _linha_estrategia(linha)
        if registro:
            return registro
    except Exception:
        logger.warning(
            "Estratégia de busca indisponível; usando a configuração padrão",
            exc_info=True,
        )
    return {
        "id": 0,
        "nome": estrategias_busca.PADRAO_NOME,
        "descricao": estrategias_busca.PADRAO_DESCRICAO,
        "padrao": 1,
        "contas": 0,
        "config": estrategias_busca.config_padrao(),
    }


def obter_estrategia_do_usuario(user_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT estrategia_busca_id FROM users WHERE id = ?", (int(user_id),)
        ).fetchone()
    if not linha or not linha["estrategia_busca_id"]:
        return None
    return int(linha["estrategia_busca_id"])


def _validar_nome_estrategia(nome: str) -> str:
    nome = " ".join((nome or "").split())
    if not nome:
        raise ValueError("Dê um nome para a estratégia.")
    if len(nome) > 80:
        raise ValueError("O nome da estratégia deve ter até 80 caracteres.")
    return nome


def criar_estrategia_busca(nome, descricao="", config=None) -> int:
    from app.core import estrategias_busca as core

    nome = _validar_nome_estrategia(nome)
    config = core.normalizar_config(config or core.config_padrao())
    agora = _agora_utc()
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO estrategia_busca
                (nome, descricao, padrao, config_json, criado_em, atualizado_em)
            VALUES (?, ?, 0, ?, ?, ?)
            RETURNING id
            """,
            (
                nome,
                " ".join((descricao or "").split())[:500],
                json.dumps(config, ensure_ascii=False),
                agora,
                agora,
            ),
        )
        return cur.fetchone()["id"]


def atualizar_estrategia_busca(estrategia_id, nome, descricao="", config=None) -> bool:
    from app.core import estrategias_busca as core

    nome = _validar_nome_estrategia(nome)
    config = core.normalizar_config(config or core.config_padrao())
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE estrategia_busca
            SET nome = ?, descricao = ?, config_json = ?, atualizado_em = ?
            WHERE id = ?
            """,
            (
                nome,
                " ".join((descricao or "").split())[:500],
                json.dumps(config, ensure_ascii=False),
                _agora_utc(),
                int(estrategia_id),
            ),
        )
        return cur.rowcount > 0


def definir_estrategia_padrao(estrategia_id) -> None:
    estrategia_id = int(estrategia_id)
    with conexao() as conn:
        if not conn.execute(
            "SELECT id FROM estrategia_busca WHERE id = ?", (estrategia_id,)
        ).fetchone():
            raise ValueError("Estratégia não encontrada.")
        conn.execute("UPDATE estrategia_busca SET padrao = 0 WHERE padrao = 1")
        conn.execute(
            "UPDATE estrategia_busca SET padrao = 1, atualizado_em = ? WHERE id = ?",
            (_agora_utc(), estrategia_id),
        )


def duplicar_estrategia_busca(estrategia_id, nome=None) -> int:
    original = obter_estrategia_busca(estrategia_id)
    if original is None:
        raise ValueError("Estratégia não encontrada.")
    nome = nome or f"{original['nome']} (cópia)"
    return criar_estrategia_busca(
        nome, original.get("descricao", ""), original.get("config")
    )


def contar_contas_na_estrategia(estrategia_id) -> int:
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(*) AS total FROM users WHERE estrategia_busca_id = ?",
            (int(estrategia_id),),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def excluir_estrategia_busca(estrategia_id) -> None:
    estrategia_id = int(estrategia_id)
    with conexao() as conn:
        linha = conn.execute(
            "SELECT id, nome, padrao FROM estrategia_busca WHERE id = ?",
            (estrategia_id,),
        ).fetchone()
        if not linha:
            raise ValueError("Estratégia não encontrada.")
        if linha["padrao"]:
            raise ValueError(
                "A estratégia padrão não pode ser excluída. Defina outra como "
                "padrão antes."
            )
        contas = conn.execute(
            "SELECT COUNT(*) AS total FROM users WHERE estrategia_busca_id = ?",
            (estrategia_id,),
        ).fetchone()
        total = int((contas["total"] if contas else 0) or 0)
        if total:
            raise ValueError(
                f"{total} conta(s) usam esta estratégia. Troque a estratégia "
                "dessas contas antes de excluir."
            )
        conn.execute("DELETE FROM estrategia_busca WHERE id = ?", (estrategia_id,))


def definir_estrategia_do_usuario(
    user_id, estrategia_id, *, origem="escolhida_manualmente"
) -> None:
    user_id = int(user_id)
    estrategia_id = int(estrategia_id or 0)
    with conexao() as conn:
        if not conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone():
            raise ValueError("Usuário não encontrado.")
        if estrategia_id:
            if not conn.execute(
                "SELECT id FROM estrategia_busca WHERE id = ?", (estrategia_id,)
            ).fetchone():
                raise ValueError("Estratégia de busca não encontrada.")
        else:
            estrategia_id = _id_estrategia_padrao(conn)
        conn.execute(
            "UPDATE users SET estrategia_busca_id = ?, estrategia_origem = ?"
            " WHERE id = ?",
            (estrategia_id, (origem or "")[:40], user_id),
        )


def vincular_estrategia_padrao(user_id) -> bool:
    with conexao() as conn:
        padrao = _id_estrategia_padrao(conn)
        if not padrao:
            return False
        conn.execute(
            "UPDATE users SET estrategia_busca_id = ?"
            " WHERE id = ? AND estrategia_busca_id IS NULL",
            (padrao, int(user_id)),
        )


# ------------------------------------- estrategia v2: perfil, modo e receitas

# Hosts de arquivos e compartilhamento que já provaram ser onde o conteúdo
# aparece. O domínio ativo de cada um muda com o tempo: tudo é editável e
# desativável pelo admin na tela de domínios (card 03).
HOSTS_LISTA_INICIAL = (
    ("bunkr.cr", "hospedagem_arquivos"),
    ("bunkr.si", "hospedagem_arquivos"),
    ("pixeldrain.com", "hospedagem_arquivos"),
    ("gofile.io", "hospedagem_arquivos"),
    ("cyberdrop.me", "hospedagem_arquivos"),
    ("mega.nz", "hospedagem_arquivos"),
    ("mediafire.com", "hospedagem_arquivos"),
    ("saint.to", "hospedagem_arquivos"),
    ("imgbox.com", "indice_albuns"),
    ("jpg5.su", "indice_albuns"),
)

RECEITAS_ESTRATEGIA = (
    {
        "nome": "Equilibrada",
        "descricao": (
            "Meio-termo: identidade, site confirmado e site específico, "
            "com 3 tentativas de imagem."
        ),
        "config": {
            "modelos": ["M1", "M2", "M4"],
            "maximo_consultas": 20,
            "busca_imagem_limite": 3,
            "limiar_revisao": 35,
            "limiar_vazamento": 60,
            "origens_site": ["focos", "aprovados"],
        },
    },
    {
        "nome": "Econômica",
        "descricao": "Só o @ com dois termos, sem busca por imagem.",
        "config": {
            "modelos": ["M1"],
            "termos": ["vazado", "leaked"],
            "maximo_consultas": 8,
            "busca_imagem": False,
            "busca_imagem_limite": 0,
            "pos_busca_imagens": False,
            "pos_busca_validacao": True,
            "pos_busca_reuploads": False,
        },
    },
    {
        "nome": "Ampla (investigação)",
        "descricao": "Mais termos, variações de conteúdo e período de um ano.",
        "config": {
            "modelos": ["M1", "M2", "M3"],
            "termos": [
                "vazado",
                "vazada",
                "vazou",
                "leaked",
                "leak",
                "nude",
                "nudes",
                "exposed",
                "onlyfans",
                "pack",
                "conteudo completo",
                "conteúdo completo",
                "download",
                "xvideos",
                "porn",
            ],
            "maximo_termos_m1": 10,
            "maximo_consultas": 36,
            "periodo": "y",
            "varredura_inicial": {
                "periodo": "",
                "maximo_consultas": 40,
                "modelos": ["M1", "M2", "M3"],
            },
            "monitoramento": {
                "periodo": "y",
                "maximo_consultas": 24,
                "modelos": ["M1", "M2"],
            },
        },
    },
    {
        "nome": "Cirúrgica por site",
        "descricao": "Identidade e nome dentro dos sites de foco do operador.",
        "config": {
            "modelos": ["M1", "M4"],
            "origens_site": ["focos"],
            "maximo_consultas": 12,
        },
    },
    {
        "nome": "Só identidade",
        "descricao": "Um termo e cinco consultas. Nada de imagem nem pós-busca.",
        "config": {
            "modelos": ["M1"],
            "termos": ["vazado"],
            "maximo_consultas": 5,
            "busca_imagem": False,
            "busca_imagem_limite": 0,
            "pos_busca_imagens": False,
            "pos_busca_validacao": False,
            "pos_busca_reuploads": False,
        },
    },
    {
        "nome": "Nome comum",
        "descricao": "Para nomes com homônimos: usa exclusões e contexto da conta.",
        "config": {
            "modelos": ["M1", "M2", "M4"],
            "origens_site": ["focos", "aprovados", "lista_inicial"],
            "maximo_consultas": 24,
            "busca_imagem_limite": 4,
            "limiar_revisao": 35,
            "limiar_vazamento": 65,
        },
    },
    {
        "nome": "Homônimo famoso",
        "descricao": (
            "Nome sozinho nunca vira consulta; provável vazamento só com "
            "imagem validada."
        ),
        "config": {
            "modelos": ["M1", "M2", "M4"],
            "origens_site": ["focos", "aprovados", "lista_inicial"],
            "maximo_consultas": 20,
            "busca_imagem_limite": 6,
            "limiar_revisao": 40,
            "limiar_vazamento": 70,
            "exigir_validacao_imagem": True,
        },
    },
)

PERFIS_SUGERIDOS = {
    "nome_raro": "Equilibrada",
    "nome_comum": "Nome comum",
    "homonimo_famoso": "Homônimo famoso",
}


def _adicionar_coluna(conn, tabela: str, coluna: str, definicao: str) -> None:
    if usando_postgresql():
        conn.execute(
            f"ALTER TABLE {tabela} ADD COLUMN IF NOT EXISTS {coluna} {definicao}"
        )
        return
    existentes = {linha["name"] for linha in conn.execute(f"PRAGMA table_info({tabela})")}
    if coluna not in existentes:
        conn.execute(f"ALTER TABLE {tabela} ADD COLUMN {coluna} {definicao}")


def semear_hosts_lista_inicial() -> int:
    """Cadastra só o que ainda não existe; rodar de novo não duplica."""
    inseridos = 0
    with conexao() as conn:
        for dominio, tipo in HOSTS_LISTA_INICIAL:
            cur = conn.execute(
                """
                INSERT INTO dominio_suspeito (dominio, tipo, status, origem, motivos)
                VALUES (?, ?, 'aprovado', 'lista_inicial', '{}')
                ON CONFLICT (dominio) DO NOTHING
                """,
                (dominio, tipo),
            )
            inseridos += int(cur.rowcount or 0)
    return inseridos


def hosts_lista_inicial() -> list[dict]:
    """Hosts da lista inicial ativos, no formato das consultas de nome.

    Um domínio que já existia na lista de domínios entra mesmo sem a marca de
    origem: a semente não altera o que já estava lá (card 03).
    """
    dominios = [dominio for dominio, _ in HOSTS_LISTA_INICIAL]
    marcadores = ", ".join("?" for _ in dominios)
    try:
        with conexao() as conn:
            linhas = conn.execute(
                f"""
                SELECT dominio, tipo FROM dominio_suspeito
                WHERE status <> 'rejeitado'
                  AND COALESCE(ativo, 'desconhecido') <> 'nao'
                  AND (origem = 'lista_inicial' OR dominio IN ({marcadores}))
                ORDER BY dominio
                """,
                tuple(dominios),
            ).fetchall()
    except Exception:
        return []
    return [
        {
            "host": linha["dominio"],
            "tipo": linha["tipo"],
            "termo": linha["dominio"].split(".")[0],
            "padroes": (),
        }
        for linha in linhas
    ]


def semear_receitas_estrategia() -> int:
    """As receitas prontas, criadas uma vez e nunca sobrescritas (card 06)."""
    from app.core import estrategias_busca

    criadas = 0
    with conexao() as conn:
        existentes = {
            linha["nome"].strip().lower()
            for linha in conn.execute("SELECT nome FROM estrategia_busca").fetchall()
        }
        agora = _agora_utc()
        for receita in RECEITAS_ESTRATEGIA:
            if receita["nome"].strip().lower() in existentes:
                continue
            # Parte da fábrica (e não da padrão já normalizada): assim os
            # conjuntos de modo herdam o teto da receita em vez de copiar 18.
            config = estrategias_busca.normalizar_config(
                {**estrategias_busca.CONFIG_PADRAO, **receita["config"]}
            )
            conn.execute(
                """
                INSERT INTO estrategia_busca
                    (nome, descricao, padrao, config_json, criado_em, atualizado_em)
                VALUES (?, ?, 0, ?, ?, ?)
                """,
                (
                    receita["nome"],
                    receita["descricao"],
                    json.dumps(config, ensure_ascii=False),
                    agora,
                    agora,
                ),
            )
            criadas += 1
    return criadas


def _semear_perfil_estrategia(conn) -> None:
    nomes = {
        linha["nome"]: linha["id"]
        for linha in conn.execute("SELECT id, nome FROM estrategia_busca").fetchall()
    }
    for perfil, nome in PERFIS_SUGERIDOS.items():
        estrategia_id = nomes.get(nome)
        if not estrategia_id:
            continue
        conn.execute(
            "INSERT INTO perfil_nome_estrategia (perfil, estrategia_id, atualizado_em)"
            " VALUES (?, ?, ?) ON CONFLICT (perfil) DO NOTHING",
            (perfil, estrategia_id, _agora_utc()),
        )


def mapa_perfil_estrategia() -> dict:
    """Perfil do nome -> estratégia sugerida (o admin pode trocar)."""
    try:
        with conexao() as conn:
            return {
                linha["perfil"]: int(linha["estrategia_id"] or 0)
                for linha in conn.execute(
                    "SELECT perfil, estrategia_id FROM perfil_nome_estrategia"
                ).fetchall()
            }
    except Exception:
        return {}


def definir_estrategia_do_perfil(perfil: str, estrategia_id) -> None:
    from app.core import estrategias_busca

    if perfil not in estrategias_busca.PERFIS_NOME or perfil == "nao_definido":
        raise ValueError("Perfil do nome desconhecido.")
    estrategia_id = int(estrategia_id or 0)
    with conexao() as conn:
        if estrategia_id and not conn.execute(
            "SELECT id FROM estrategia_busca WHERE id = ?", (estrategia_id,)
        ).fetchone():
            raise ValueError("Estratégia de busca não encontrada.")
        conn.execute(
            """
            INSERT INTO perfil_nome_estrategia (perfil, estrategia_id, atualizado_em)
            VALUES (?, ?, ?)
            ON CONFLICT (perfil) DO UPDATE SET
                estrategia_id = excluded.estrategia_id,
                atualizado_em = excluded.atualizado_em
            """,
            (perfil, estrategia_id or None, _agora_utc()),
        )


def _migrar_estrategia_busca_v2() -> None:
    """Colunas e tabelas dos cards 03 a 11, com as sementes idempotentes."""
    pk = (
        "BIGSERIAL PRIMARY KEY"
        if usando_postgresql()
        else "INTEGER PRIMARY KEY AUTOINCREMENT"
    )
    id_tipo = "BIGINT" if usando_postgresql() else "INTEGER"
    with conexao() as conn:
        for coluna, definicao in (
            ("perfil_nome", "TEXT NOT NULL DEFAULT 'nao_definido'"),
            ("termos_exclusao", "TEXT NOT NULL DEFAULT ''"),
            ("termos_contexto", "TEXT NOT NULL DEFAULT ''"),
            ("estrategia_origem", "TEXT NOT NULL DEFAULT ''"),
            ("varredura_inicial_em", "TEXT NOT NULL DEFAULT ''"),
            ("varredura_inicial_execucao_id", f"{id_tipo}"),
            ("escalada_pendente", "TEXT NOT NULL DEFAULT ''"),
        ):
            _adicionar_coluna(conn, "users", coluna, definicao)
        for coluna, definicao in (
            ("estrategia_id", f"{id_tipo}"),
            ("estrategia_nome", "TEXT NOT NULL DEFAULT ''"),
            ("provedor", "TEXT NOT NULL DEFAULT ''"),
            ("modo", "TEXT NOT NULL DEFAULT ''"),
            ("chamadas", "INTEGER NOT NULL DEFAULT 1"),
            ("resultados", "INTEGER NOT NULL DEFAULT 0"),
            ("candidatos", "INTEGER NOT NULL DEFAULT 0"),
            ("escalada", "TEXT NOT NULL DEFAULT ''"),
        ):
            _adicionar_coluna(conn, "consulta_log", coluna, definicao)
        _adicionar_coluna(conn, "busca_execucao", "modo", "TEXT NOT NULL DEFAULT ''")
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS perfil_nome_estrategia (
                perfil TEXT PRIMARY KEY,
                estrategia_id {id_tipo},
                atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            f"""
            CREATE TABLE IF NOT EXISTS escalada_busca_log (
                id {pk},
                criadora_id {id_tipo} NOT NULL,
                execucao_id {id_tipo},
                estrategia_id {id_tipo},
                acao TEXT NOT NULL DEFAULT '',
                motivo TEXT NOT NULL DEFAULT '',
                criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS escalada_busca_log_conta"
            " ON escalada_busca_log (criadora_id, criado_em)"
        )
    semear_hosts_lista_inicial()
    semear_receitas_estrategia()
    with conexao() as conn:
        _semear_perfil_estrategia(conn)
        # Contas antigas já estavam na padrão: registra a origem do vínculo
        # uma vez, para o relatório distinguir do vínculo escolhido depois.
        conn.execute(
            "UPDATE users SET estrategia_origem = 'padrao_automatica'"
            " WHERE estrategia_origem = '' AND estrategia_busca_id IS NOT NULL"
        )


def dados_estrategia_do_usuario(user_id) -> dict:
    """Perfil do nome, termos da criadora e origem do vínculo da estratégia."""
    from app.core import estrategias_busca

    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT u.perfil_nome, u.termos_exclusao, u.termos_contexto,
                   u.estrategia_origem, u.varredura_inicial_em,
                   u.escalada_pendente
            FROM users u WHERE u.id = ?
            """,
            (int(user_id),),
        ).fetchone()
    if not linha:
        return {
            "perfil_nome": "nao_definido",
            "termos_exclusao": [],
            "termos_contexto": [],
            "estrategia_origem": "",
            "varredura_inicial_em": "",
            "escalada_pendente": {},
        }
    registro = dict(linha)
    perfil = registro.get("perfil_nome") or "nao_definido"
    registro["perfil_nome"] = (
        perfil if perfil in estrategias_busca.PERFIS_NOME else "nao_definido"
    )

    def _lista(valor):
        return [item.strip() for item in str(valor or "").split("\n") if item.strip()]

    registro["termos_exclusao"] = _lista(registro.get("termos_exclusao"))
    registro["termos_contexto"] = _lista(registro.get("termos_contexto"))
    pendente = registro.get("escalada_pendente") or ""
    try:
        registro["escalada_pendente"] = json.loads(pendente) if pendente else {}
    except (TypeError, ValueError):
        registro["escalada_pendente"] = {}
    return registro


def definir_perfil_nome(user_id, perfil: str) -> None:
    from app.core import estrategias_busca

    perfil = (perfil or "nao_definido").strip().lower()
    if perfil not in estrategias_busca.PERFIS_NOME:
        raise ValueError("Perfil do nome desconhecido.")
    with conexao() as conn:
        conn.execute(
            "UPDATE users SET perfil_nome = ? WHERE id = ?", (perfil, int(user_id))
        )


def definir_termos_da_criadora(user_id, exclusao="", contexto="") -> None:
    from app.core.consultas_vazamento import (
        MAXIMO_TERMOS_CONTEXTO,
        MAXIMO_TERMOS_EXCLUSAO,
    )

    def _limpar(valor, limite):
        itens = []
        for item in re.split(r"[\n,;]", str(valor or "")):
            item = " ".join(item.split())
            if item and item.lower() not in {i.lower() for i in itens}:
                itens.append(item[:40])
        return "\n".join(itens[:limite])

    with conexao() as conn:
        conn.execute(
            "UPDATE users SET termos_exclusao = ?, termos_contexto = ? WHERE id = ?",
            (
                _limpar(exclusao, MAXIMO_TERMOS_EXCLUSAO),
                _limpar(contexto, MAXIMO_TERMOS_CONTEXTO),
                int(user_id),
            ),
        )


def sugestao_estrategia(user_id) -> dict | None:
    """Estratégia sugerida pelo perfil do nome, se ainda não for a atual."""
    dados = dados_estrategia_do_usuario(user_id)
    perfil = dados["perfil_nome"]
    if perfil == "nao_definido" or dados.get("estrategia_origem") == "mantida_manual":
        return None
    estrategia_id = mapa_perfil_estrategia().get(perfil)
    if not estrategia_id or estrategia_id == obter_estrategia_do_usuario(user_id):
        return None
    estrategia = obter_estrategia_busca(estrategia_id)
    if not estrategia:
        return None
    return {
        "perfil": perfil,
        "estrategia_id": estrategia_id,
        "estrategia_nome": estrategia["nome"],
    }


def aplicar_estrategia_sugerida(user_id) -> dict | None:
    sugestao = sugestao_estrategia(user_id)
    if not sugestao:
        return None
    definir_estrategia_do_usuario(
        user_id, sugestao["estrategia_id"], origem="sugerida_aceita"
    )
    return sugestao


def marcar_estrategia_mantida(user_id) -> None:
    """O admin viu a sugestão e escolheu continuar na estratégia atual."""
    with conexao() as conn:
        conn.execute(
            "UPDATE users SET estrategia_origem = 'mantida_manual' WHERE id = ?",
            (int(user_id),),
        )


def modo_busca_da_conta(user_id) -> str:
    """Conta sem varredura inicial concluída começa pela varredura completa."""
    dados = dados_estrategia_do_usuario(user_id)
    return "inicial" if not dados.get("varredura_inicial_em") else "continuo"


def concluir_varredura_inicial(user_id, execucao_id=None) -> None:
    with conexao() as conn:
        conn.execute(
            "UPDATE users SET varredura_inicial_em = ?,"
            " varredura_inicial_execucao_id = ? WHERE id = ?",
            (_agora_utc(), execucao_id or None, int(user_id)),
        )


def reabrir_varredura_inicial(user_id) -> None:
    """O admin pediu para refazer tudo: a próxima busca volta ao modo inicial."""
    with conexao() as conn:
        conn.execute(
            "UPDATE users SET varredura_inicial_em = '',"
            " varredura_inicial_execucao_id = NULL WHERE id = ?",
            (int(user_id),),
        )


def registrar_modo_execucao(execucao_id, modo: str) -> None:
    with conexao() as conn:
        conn.execute(
            "UPDATE busca_execucao SET modo = ? WHERE id = ?",
            ((modo or "")[:20], int(execucao_id)),
        )


def agendar_escalada(user_id, decisao: dict) -> None:
    with conexao() as conn:
        conn.execute(
            "UPDATE users SET escalada_pendente = ? WHERE id = ?",
            (
                json.dumps(
                    {
                        "acao": decisao.get("acao", ""),
                        "motivo": decisao.get("motivo", ""),
                        "estrategia_id": int(decisao.get("estrategia_id") or 0),
                        "agendada_em": _agora_utc(),
                    },
                    ensure_ascii=False,
                ),
                int(user_id),
            ),
        )


def consumir_escalada_pendente(user_id) -> dict:
    """Lê e limpa a escalada agendada: cada uma vale para uma execução só."""
    dados = dados_estrategia_do_usuario(user_id).get("escalada_pendente") or {}
    if not dados:
        return {}
    with conexao() as conn:
        conn.execute(
            "UPDATE users SET escalada_pendente = '' WHERE id = ?", (int(user_id),)
        )
    return dados


def registrar_escalada(
    criadora_id, execucao_id, acao: str, motivo: str, estrategia_id=0
) -> None:
    with conexao() as conn:
        conn.execute(
            """
            INSERT INTO escalada_busca_log
                (criadora_id, execucao_id, estrategia_id, acao, motivo, criado_em)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                int(criadora_id),
                execucao_id or None,
                int(estrategia_id or 0) or None,
                (acao or "")[:40],
                (motivo or "")[:500],
                _agora_utc(),
            ),
        )


def contar_escaladas(criadora_id, dias: int = 7) -> int:
    corte = (datetime.now(timezone.utc) - timedelta(days=max(1, int(dias)))).isoformat()
    with conexao() as conn:
        linha = conn.execute(
            "SELECT COUNT(*) AS total FROM escalada_busca_log"
            " WHERE criadora_id = ? AND criado_em >= ?",
            (int(criadora_id), corte),
        ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def listar_escaladas(criadora_id, limite: int = 10) -> list[dict]:
    with conexao() as conn:
        return [
            dict(linha)
            for linha in conn.execute(
                "SELECT acao, motivo, execucao_id, criado_em FROM escalada_busca_log"
                " WHERE criadora_id = ? ORDER BY id DESC LIMIT ?",
                (int(criadora_id), int(limite)),
            ).fetchall()
        ]


def contar_buscas_sem_novos(criadora_id, limite: int = 3) -> int:
    """Quantas buscas contínuas seguidas terminaram sem candidato novo."""
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT resumo_json FROM busca_execucao
            WHERE criadora_id = ? AND status = 'concluida'
            ORDER BY id DESC LIMIT ?
            """,
            (int(criadora_id), max(1, int(limite))),
        ).fetchall()
    seguidas = 0
    for linha in linhas:
        resumo = linha["resumo_json"]
        if not isinstance(resumo, dict):
            try:
                resumo = json.loads(resumo or "{}")
            except (TypeError, ValueError):
                resumo = {}
        if str(resumo.get("modo") or "").startswith("inicial"):
            break
        if int(resumo.get("novos") or 0) == 0:
            seguidas += 1
        else:
            break
    return seguidas


def cancelar_jobs_imagem_pendentes(criadora_id, motivo="sem consentimento") -> int:
    """Revogação de consentimento para a fila de imagens da conta."""
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE candidato_imagem_job
               SET estado = 'cancelado', mensagem = ?, atualizado_em = ?
             WHERE criadora_id = ? AND estado = 'pendente'
            """,
            ((motivo or "")[:200], _agora_utc(), int(criadora_id)),
        )
        return int(cur.rowcount or 0)


def rebaixar_sem_imagem_validada(execucao_id, criadora_id) -> int:
    """Sem imagem validada, nada é marcado como provável vazamento (card 06)."""
    with conexao() as conn:
        cur = conn.execute(
            """
            UPDATE search_candidates
               SET classificacao = 'indefinido'
             WHERE execucao_id = ? AND user_id = ?
               AND classificacao = 'provavel_vazamento'
               AND NOT EXISTS (
                   SELECT 1 FROM avaliacao_candidato a
                    WHERE a.candidato_id = search_candidates.id
                      AND a.faixa = 'validado'
               )
            """,
            (int(execucao_id), int(criadora_id)),
        )
        return int(cur.rowcount or 0)


def rendimento_consultas(desde="", ate="") -> list[dict]:
    """Chamadas, candidatos e confirmados por bloco, provedor e criadora."""
    filtros = []
    parametros: list = []
    if desde:
        filtros.append("e.criada_em >= ?")
        parametros.append(desde)
    if ate:
        filtros.append("e.criada_em <= ?")
        parametros.append(ate)
    onde = (" WHERE " + " AND ".join(filtros)) if filtros else ""
    with conexao() as conn:
        linhas = conn.execute(
            f"""
            WITH base AS (
                SELECT l.id, l.estrategia_id, l.estrategia_nome, l.modelo,
                       l.provedor, l.modo, l.chamadas, l.resultados, l.candidatos,
                       l.escalada, e.criadora_id, u.public_name,
                       u.estrategia_origem
                FROM consulta_log l
                JOIN busca_execucao e ON e.id = l.execucao_id
                LEFT JOIN users u ON u.id = e.criadora_id
                {onde}
            ),
            confirmados AS (
                SELECT l.id AS log_id, COUNT(DISTINCT c.id) AS total
                FROM consulta_log l
                JOIN search_candidates c ON c.consulta_log_id = l.id
                JOIN avaliacao_candidato a ON a.candidato_id = c.id
                WHERE a.decisao_humana = 'confirmado'
                GROUP BY l.id
            )
            SELECT b.estrategia_id, b.estrategia_nome, b.modelo, b.provedor,
                   b.modo, b.escalada, b.criadora_id, b.public_name,
                   b.estrategia_origem,
                   COALESCE(SUM(b.chamadas), 0) AS chamadas,
                   COALESCE(SUM(b.resultados), 0) AS resultados,
                   COALESCE(SUM(b.candidatos), 0) AS candidatos,
                   COALESCE(SUM(cf.total), 0) AS confirmados
            FROM base b LEFT JOIN confirmados cf ON cf.log_id = b.id
            GROUP BY b.estrategia_id, b.estrategia_nome, b.modelo, b.provedor,
                     b.modo, b.escalada, b.criadora_id, b.public_name,
                     b.estrategia_origem
            ORDER BY chamadas DESC, confirmados DESC
            """,
            tuple(parametros),
        ).fetchall()
    return [dict(linha) for linha in linhas]


def calibracao_notas(limiar_atual=30) -> dict:
    """Faixas de nota contra o desfecho humano, só como sugestão (card 10)."""
    faixas = {f"{inicio}-{inicio + 9}": {"confirmados": 0, "descartados": 0}
              for inicio in range(0, 100, 10)}
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT c.nota AS nota, a.decisao_humana AS decisao
            FROM search_candidates c
            JOIN avaliacao_candidato a ON a.candidato_id = c.id
            WHERE a.decisao_humana IN ('confirmado', 'rejeitado')
            """
        ).fetchall()
    confirmados = descartados = 0
    for linha in linhas:
        nota = max(0, min(99, int(linha["nota"] or 0)))
        chave = f"{(nota // 10) * 10}-{(nota // 10) * 10 + 9}"
        if linha["decisao"] == "confirmado":
            faixas[chave]["confirmados"] += 1
            confirmados += 1
        else:
            faixas[chave]["descartados"] += 1
            descartados += 1
    limiar = max(0, int(limiar_atual or 0))
    abaixo = sum(
        dados["confirmados"]
        for chave, dados in faixas.items()
        if int(chave.split("-")[1]) < limiar
    )
    acima = sum(
        dados["descartados"]
        for chave, dados in faixas.items()
        if int(chave.split("-")[0]) >= limiar + 10
    )
    return {
        "faixas": faixas,
        "confirmados": confirmados,
        "descartados": descartados,
        "resumo": [
            f"Com o corte atual em {limiar}, {abaixo} confirmado(s) ficariam de fora.",
            f"Um corte em {limiar + 10} deixaria de enviar {acima} descartado(s) "
            "à revisão.",
        ],
        "limiar_atual": limiar,
    }


# --- Telegram (cards TG 0 a 6) ----------------------------------------------

TELEGRAM_STATUS_CANAL = ("novo", "monitorando", "ignorado")
TELEGRAM_STATUS_DENUNCIA = ("registrada", "enviada", "removida", "sem_resposta")
TELEGRAM_TIPOS_DENUNCIA = ("dmca", "abuso", "app")


def _criar_tabelas_telegram(conn):
    """Tabelas do Telegram: canais, posts, cursores, sessao e denuncias.

    O canal e global (lista de sites de vazamento); o cursor de leitura e por
    criadora para que cada uma receba o post novo uma vez so. A denuncia some
    junto com a conta (ON DELETE CASCADE); o canal e a sessao ficam.
    """
    pg = usando_postgresql()
    id_pk = "BIGSERIAL PRIMARY KEY" if pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
    id_tipo = "BIGINT" if pg else "INTEGER"
    comandos = (
        f"""
        CREATE TABLE IF NOT EXISTS telegram_canal (
            id {id_pk},
            username TEXT NOT NULL UNIQUE,
            nome TEXT NOT NULL DEFAULT '',
            inscritos INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'novo',
            origem TEXT NOT NULL DEFAULT 'manual',
            criadora_id {id_tipo},
            metodo TEXT NOT NULL DEFAULT '',
            ultimo_post_id INTEGER NOT NULL DEFAULT 0,
            ultimo_post_em TEXT NOT NULL DEFAULT '',
            ultima_coleta_em TEXT,
            inscritos_anterior INTEGER NOT NULL DEFAULT 0,
            variacao_inscritos INTEGER NOT NULL DEFAULT 0,
            posts_novos INTEGER NOT NULL DEFAULT 0,
            atividade TEXT NOT NULL DEFAULT 'sem_dados',
            ultimo_erro TEXT NOT NULL DEFAULT '',
            observacao TEXT NOT NULL DEFAULT '',
            criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        "CREATE INDEX IF NOT EXISTS telegram_canal_status"
        " ON telegram_canal (status, username)",
        f"""
        CREATE TABLE IF NOT EXISTS telegram_post (
            id {id_pk},
            canal_id {id_tipo} NOT NULL REFERENCES telegram_canal(id) ON DELETE CASCADE,
            post_id INTEGER NOT NULL,
            link TEXT NOT NULL,
            data_post TEXT NOT NULL DEFAULT '',
            texto TEXT NOT NULL DEFAULT '',
            tipo_midia TEXT NOT NULL DEFAULT '',
            visualizacoes INTEGER NOT NULL DEFAULT 0,
            miniatura_url TEXT NOT NULL DEFAULT '',
            origem TEXT NOT NULL DEFAULT '',
            primeira_vez_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (canal_id, post_id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS telegram_post_canal"
        " ON telegram_post (canal_id, post_id)",
        f"""
        CREATE TABLE IF NOT EXISTS telegram_cursor_criadora (
            criadora_id {id_tipo} NOT NULL,
            canal_id {id_tipo} NOT NULL,
            ultimo_post_id INTEGER NOT NULL DEFAULT 0,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (criadora_id, canal_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS telegram_sessao (
            id INTEGER PRIMARY KEY,
            sessao_cifrada TEXT NOT NULL,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """,
        f"""
        CREATE TABLE IF NOT EXISTS telegram_denuncia (
            id {id_pk},
            criadora_id {id_tipo} NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            leak_id {id_tipo},
            pedido_id {id_tipo},
            canal TEXT NOT NULL DEFAULT '',
            post_url TEXT NOT NULL DEFAULT '',
            tipo TEXT NOT NULL DEFAULT 'dmca',
            destinatario TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'registrada',
            proxima_checagem_em TEXT,
            ultima_checagem_em TEXT,
            checagem_resultado TEXT NOT NULL DEFAULT '',
            registrada_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            enviada_em TEXT,
            removida_em TEXT,
            atualizado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            observacao TEXT NOT NULL DEFAULT ''
        )
        """,
        "CREATE INDEX IF NOT EXISTS telegram_denuncia_status"
        " ON telegram_denuncia (status, proxima_checagem_em)",
    )
    for comando in comandos:
        conn.execute(comando)


def salvar_canal_telegram(
    username,
    *,
    nome="",
    inscritos=0,
    status=None,
    origem="manual",
    criadora_id=None,
    metodo="",
    observacao="",
):
    """Cria ou completa um canal do Telegram sem rebaixar o status existente."""
    username = (username or "").strip().lower().lstrip("@")
    if not re.fullmatch(r"[a-z0-9_]{3,64}", username or ""):
        raise ValueError("Canal do Telegram inválido.")
    if status is not None and status not in TELEGRAM_STATUS_CANAL:
        raise ValueError("Status do canal inválido.")
    agora = _agora_utc()
    with conexao() as conn:
        linha = conn.execute(
            "SELECT * FROM telegram_canal WHERE username = ?", (username,)
        ).fetchone()
        if linha is None:
            cur = conn.execute(
                """
                INSERT INTO telegram_canal
                    (username, nome, inscritos, status, origem, criadora_id,
                     metodo, observacao, criado_em, atualizado_em)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                RETURNING id
                """,
                (
                    username,
                    (nome or "").strip()[:200],
                    max(0, int(inscritos or 0)),
                    status or "novo",
                    (origem or "manual")[:20],
                    int(criadora_id) if criadora_id else None,
                    (metodo or "")[:20],
                    (observacao or "").strip()[:500],
                    agora,
                    agora,
                ),
            )
            canal_id = cur.fetchone()["id"]
            criado = True
        else:
            canal_id = linha["id"]
            criado = False
            campos = {}
            if (nome or "").strip():
                campos["nome"] = nome.strip()[:200]
            if int(inscritos or 0) > 0:
                campos["inscritos"] = int(inscritos)
            if status and status != linha["status"]:
                campos["status"] = status
            if (metodo or "").strip():
                campos["metodo"] = metodo.strip()[:20]
            if (observacao or "").strip():
                campos["observacao"] = observacao.strip()[:500]
            if criadora_id and not linha["criadora_id"]:
                campos["criadora_id"] = int(criadora_id)
            if campos:
                campos["atualizado_em"] = agora
                sets = ", ".join(f"{campo} = ?" for campo in campos)
                conn.execute(
                    f"UPDATE telegram_canal SET {sets} WHERE id = ?",
                    (*campos.values(), canal_id),
                )
    canal = obter_canal_telegram(canal_id=canal_id)
    return {**(canal or {}), "criado": criado}


def obter_canal_telegram(canal_id=None, username=None):
    with conexao() as conn:
        if canal_id:
            linha = conn.execute(
                """
                SELECT c.*, (SELECT COUNT(*) FROM telegram_post p
                             WHERE p.canal_id = c.id) AS posts
                FROM telegram_canal c WHERE c.id = ?
                """,
                (int(canal_id),),
            ).fetchone()
        else:
            username = (username or "").strip().lower().lstrip("@")
            linha = conn.execute(
                """
                SELECT c.*, (SELECT COUNT(*) FROM telegram_post p
                             WHERE p.canal_id = c.id) AS posts
                FROM telegram_canal c WHERE c.username = ?
                """,
                (username,),
            ).fetchone()
    return dict(linha) if linha else None


def listar_canais_telegram(status=None, limite=None):
    sql = (
        "SELECT c.*, (SELECT COUNT(*) FROM telegram_post p"
        " WHERE p.canal_id = c.id) AS posts"
        " FROM telegram_canal c"
    )
    parametros = []
    if status:
        sql += " WHERE c.status = ?"
        parametros.append(status)
    sql += (
        " ORDER BY CASE c.status WHEN 'monitorando' THEN 0"
        " WHEN 'novo' THEN 1 ELSE 2 END, LOWER(COALESCE(NULLIF(c.nome, ''), c.username))"
    )
    if limite:
        sql += " LIMIT ?"
        parametros.append(int(limite))
    with conexao() as conn:
        return [dict(linha) for linha in conn.execute(sql, tuple(parametros)).fetchall()]


def listar_canais_telegram_para_coleta(intervalo_minutos=60, limite=10):
    """Canais monitorando cuja ultima leitura ja passou do intervalo."""
    limite_data = (
        datetime.now(timezone.utc) - timedelta(minutes=max(0, int(intervalo_minutos or 0)))
    ).isoformat()
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT * FROM telegram_canal
            WHERE status = 'monitorando'
              AND (ultima_coleta_em IS NULL OR ultima_coleta_em <= ?)
            ORDER BY CASE WHEN ultima_coleta_em IS NULL THEN 0 ELSE 1 END,
                     ultima_coleta_em ASC, LOWER(username)
            LIMIT ?
            """,
            (limite_data, int(limite)),
        ).fetchall()
    return [dict(linha) for linha in linhas]


def atualizar_canal_telegram(canal_id, campos):
    permitidos = {
        "nome",
        "inscritos",
        "status",
        "metodo",
        "ultimo_post_id",
        "ultimo_post_em",
        "ultima_coleta_em",
        "inscritos_anterior",
        "variacao_inscritos",
        "posts_novos",
        "atividade",
        "ultimo_erro",
        "observacao",
    }
    dados = {}
    for campo, valor in (campos or {}).items():
        if campo in permitidos:
            dados[campo] = valor
    if not dados:
        return False
    dados["atualizado_em"] = _agora_utc()
    sets = ", ".join(f"{campo} = ?" for campo in dados)
    with conexao() as conn:
        cur = conn.execute(
            f"UPDATE telegram_canal SET {sets} WHERE id = ?",
            (*dados.values(), int(canal_id)),
        )
        return cur.rowcount > 0


def contar_canais_telegram():
    with conexao() as conn:
        linhas = conn.execute(
            "SELECT status, COUNT(*) AS total FROM telegram_canal GROUP BY status"
        ).fetchall()
    return {linha["status"]: int(linha["total"] or 0) for linha in linhas}


def salvar_post_telegram(canal_id, post):
    """Grava um post do canal; falso quando ele ja existia."""
    post_id = int(post.get("post_id") or 0)
    if not post_id:
        return False
    with conexao() as conn:
        existente = conn.execute(
            "SELECT id FROM telegram_post WHERE canal_id = ? AND post_id = ?",
            (int(canal_id), post_id),
        ).fetchone()
        if existente:
            visualizacoes = int(post.get("visualizacoes") or 0)
            if visualizacoes:
                conn.execute(
                    "UPDATE telegram_post SET visualizacoes = ? WHERE id = ?",
                    (visualizacoes, existente["id"]),
                )
            return False
        conn.execute(
            """
            INSERT INTO telegram_post
                (canal_id, post_id, link, data_post, texto, tipo_midia,
                 visualizacoes, miniatura_url, origem, primeira_vez_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(canal_id),
                post_id,
                (post.get("link") or "")[:500],
                (post.get("data") or "")[:40],
                (post.get("texto") or "")[:4000],
                (post.get("tipo_midia") or "")[:20],
                max(0, int(post.get("visualizacoes") or 0)),
                (post.get("miniatura_url") or "")[:1000],
                (post.get("origem") or "")[:20],
                _agora_utc(),
            ),
        )
        return True


def listar_posts_telegram(canal_id, depois_de=0, limite=200):
    with conexao() as conn:
        linhas = conn.execute(
            """
            SELECT * FROM telegram_post
            WHERE canal_id = ? AND post_id > ?
            ORDER BY post_id ASC LIMIT ?
            """,
            (int(canal_id), int(depois_de or 0), int(limite)),
        ).fetchall()
    return [dict(linha) for linha in linhas]


def contar_posts_telegram(canal_id=None):
    with conexao() as conn:
        if canal_id:
            linha = conn.execute(
                "SELECT COUNT(*) AS total FROM telegram_post WHERE canal_id = ?",
                (int(canal_id),),
            ).fetchone()
        else:
            linha = conn.execute(
                "SELECT COUNT(*) AS total FROM telegram_post"
            ).fetchone()
    return int((linha["total"] if linha else 0) or 0)


def obter_cursor_telegram(criadora_id, canal_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT ultimo_post_id FROM telegram_cursor_criadora"
            " WHERE criadora_id = ? AND canal_id = ?",
            (int(criadora_id), int(canal_id)),
        ).fetchone()
    return int((linha["ultimo_post_id"] if linha else 0) or 0)


def avancar_cursor_telegram(criadora_id, canal_id, post_id):
    """Guarda o maior post ja processado para a criadora naquele canal."""
    post_id = int(post_id or 0)
    if post_id <= 0:
        return False
    atual = obter_cursor_telegram(criadora_id, canal_id)
    novo = max(atual, post_id)
    agora = _agora_utc()
    with conexao() as conn:
        existente = conn.execute(
            "SELECT 1 FROM telegram_cursor_criadora"
            " WHERE criadora_id = ? AND canal_id = ?",
            (int(criadora_id), int(canal_id)),
        ).fetchone()
        if existente:
            conn.execute(
                """
                UPDATE telegram_cursor_criadora
                   SET ultimo_post_id = ?, atualizado_em = ?
                 WHERE criadora_id = ? AND canal_id = ?
                """,
                (novo, agora, int(criadora_id), int(canal_id)),
            )
        else:
            conn.execute(
                """
                INSERT INTO telegram_cursor_criadora
                    (criadora_id, canal_id, ultimo_post_id, atualizado_em)
                VALUES (?, ?, ?, ?)
                """,
                (int(criadora_id), int(canal_id), novo, agora),
            )
    return True


def salvar_sessao_telegram(sessao_cifrada):
    agora = _agora_utc()
    with conexao() as conn:
        existente = conn.execute(
            "SELECT id FROM telegram_sessao WHERE id = 1"
        ).fetchone()
        if existente:
            conn.execute(
                "UPDATE telegram_sessao SET sessao_cifrada = ?, atualizado_em = ?"
                " WHERE id = 1",
                (sessao_cifrada, agora),
            )
        else:
            conn.execute(
                "INSERT INTO telegram_sessao (id, sessao_cifrada, atualizado_em)"
                " VALUES (1, ?, ?)",
                (sessao_cifrada, agora),
            )


def obter_sessao_telegram():
    with conexao() as conn:
        linha = conn.execute(
            "SELECT sessao_cifrada, atualizado_em FROM telegram_sessao WHERE id = 1"
        ).fetchone()
    return dict(linha) if linha else None


def apagar_sessao_telegram():
    with conexao() as conn:
        conn.execute("DELETE FROM telegram_sessao WHERE id = 1")


def criar_denuncia_telegram(
    criadora_id,
    *,
    leak_id=None,
    pedido_id=None,
    canal="",
    post_url="",
    tipo="dmca",
    destinatario="",
    status="registrada",
    proxima_checagem_em=None,
    observacao="",
):
    if tipo not in TELEGRAM_TIPOS_DENUNCIA:
        raise ValueError("Tipo de denúncia inválido.")
    if status not in TELEGRAM_STATUS_DENUNCIA:
        raise ValueError("Status de denúncia inválido.")
    agora = _agora_utc()
    enviada_em = agora if status in ("enviada", "removida", "sem_resposta") else None
    removida_em = agora if status == "removida" else None
    with conexao() as conn:
        cur = conn.execute(
            """
            INSERT INTO telegram_denuncia
                (criadora_id, leak_id, pedido_id, canal, post_url, tipo,
                 destinatario, status, proxima_checagem_em, registrada_em,
                 enviada_em, removida_em, atualizado_em, observacao)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                int(criadora_id),
                int(leak_id) if leak_id else None,
                int(pedido_id) if pedido_id else None,
                (canal or "").strip().lower().lstrip("@")[:80],
                (post_url or "").strip()[:500],
                tipo,
                (destinatario or "").strip()[:120],
                status,
                proxima_checagem_em,
                agora,
                enviada_em,
                removida_em,
                agora,
                (observacao or "").strip()[:1000],
            ),
        )
        return cur.fetchone()["id"]


def obter_denuncia_telegram(denuncia_id):
    with conexao() as conn:
        linha = conn.execute(
            "SELECT * FROM telegram_denuncia WHERE id = ?", (int(denuncia_id),)
        ).fetchone()
    return dict(linha) if linha else None


def listar_denuncias_telegram(
    leak_id=None,
    criadora_id=None,
    status=None,
    para_checar=False,
    limite=None,
):
    sql = (
        "SELECT d.*, u.public_name, u.username, u.public_handle"
        " FROM telegram_denuncia d"
        " JOIN users u ON u.id = d.criadora_id"
    )
    condicoes = []
    parametros = []
    if leak_id:
        condicoes.append("d.leak_id = ?")
        parametros.append(int(leak_id))
    if criadora_id:
        condicoes.append("d.criadora_id = ?")
        parametros.append(int(criadora_id))
    if status:
        condicoes.append("d.status = ?")
        parametros.append(status)
    if para_checar:
        condicoes.append("d.status IN ('registrada', 'enviada')")
        condicoes.append("d.proxima_checagem_em IS NOT NULL")
        condicoes.append("d.proxima_checagem_em <= ?")
        parametros.append(_agora_utc())
    if condicoes:
        sql += " WHERE " + " AND ".join(condicoes)
    sql += " ORDER BY d.registrada_em DESC, d.id DESC"
    if limite:
        sql += " LIMIT ?"
        parametros.append(int(limite))
    with conexao() as conn:
        return [
            dict(linha) for linha in conn.execute(sql, tuple(parametros)).fetchall()
        ]


def atualizar_denuncia_telegram(denuncia_id, campos):
    permitidos = {
        "status",
        "tipo",
        "destinatario",
        "canal",
        "post_url",
        "proxima_checagem_em",
        "ultima_checagem_em",
        "checagem_resultado",
        "enviada_em",
        "removida_em",
        "observacao",
    }
    dados = {}
    for campo, valor in (campos or {}).items():
        if campo in permitidos:
            dados[campo] = valor
    if not dados:
        return False
    if "status" in dados:
        if dados["status"] not in TELEGRAM_STATUS_DENUNCIA:
            raise ValueError("Status de denúncia inválido.")
        agora = _agora_utc()
        if dados["status"] in ("enviada", "removida", "sem_resposta"):
            dados.setdefault("enviada_em", agora)
        if dados["status"] == "removida":
            dados.setdefault("removida_em", agora)
    dados["atualizado_em"] = _agora_utc()
    sets = ", ".join(f"{campo} = ?" for campo in dados)
    with conexao() as conn:
        cur = conn.execute(
            f"UPDATE telegram_denuncia SET {sets} WHERE id = ?",
            (*dados.values(), int(denuncia_id)),
        )
        return cur.rowcount > 0


def contar_denuncias_telegram_por_status():
    with conexao() as conn:
        linhas = conn.execute(
            "SELECT status, COUNT(*) AS total FROM telegram_denuncia GROUP BY status"
        ).fetchall()
    return {linha["status"]: int(linha["total"] or 0) for linha in linhas}


def contar_funil():
    """Contadores do funil inteiro, do resultado da busca ate o link removido."""
    with conexao() as conn:
        linha = conn.execute(
            """
            SELECT
              (SELECT COUNT(*) FROM search_candidates) AS encontrados,
              (SELECT COUNT(*) FROM search_candidates WHERE status <> 'pending') AS revisados,
              (SELECT COUNT(*) FROM search_candidates WHERE status = 'pending') AS na_fila,
              (SELECT COUNT(*) FROM search_candidates WHERE status = 'official') AS oficiais,
              (SELECT COUNT(*) FROM search_candidates WHERE status = 'not_me') AS outra_pessoa,
              (SELECT COUNT(*) FROM search_candidates WHERE status = 'unsure') AS nao_sei,
              (SELECT COUNT(*) FROM leak_reports) AS confirmados,
              (SELECT COUNT(*) FROM leak_reports
                WHERE COALESCE(situacao, 'no_ar') = 'removido') AS removidos,
              (SELECT COUNT(*) FROM pedido_remocao) AS pedidos,
              (SELECT COUNT(*) FROM pedido_remocao
                WHERE status <> 'a_enviar') AS pedidos_enviados,
              (SELECT COUNT(*) FROM pedido_remocao WHERE status = 'removido') AS pedidos_removidos,
              (SELECT COUNT(*) FROM acao_remocao) AS acoes,
              (SELECT COUNT(*) FROM acao_remocao WHERE status = 'removido') AS acoes_removidas
            """
        ).fetchone()
    return {chave: int(linha[chave] or 0) for chave in linha.keys()}


def versao_schema() -> int:
    """Versao do esquema registrada em schema_versao (0 se ainda nao existe)."""
    from app import migracoes

    return migracoes.versao_atual()
