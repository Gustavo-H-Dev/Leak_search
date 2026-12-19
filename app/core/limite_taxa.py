"""Limite global de requisicoes ao provedor de texto.

O limite e de 30 buscas por minuto no TinyFish para todas as criadoras juntas.
O total do dia fica no PostgreSQL, para sobreviver a deploy e reinicio e valer
para todos os processos. Com mais de um processo (web, worker, scheduler) um
contador em memoria nao serve para a janela de 60 s, entao ela vive no Redis.
Sem Redis, cai para uma janela em memoria: continua correta dentro de um
processo so, e o proprio Redis e necessario para a fila existir.

A janela e deslizante de verdade: 30 requisicoes em qualquer intervalo de 60 s,
nao 30 por minuto de relogio (que deixaria passar 60 numa virada de minuto).
"""

import logging
import os
import threading
import time
import uuid
from collections import defaultdict, deque
from datetime import datetime, timezone

from app.core import datas

logger = logging.getLogger(__name__)

JANELA_SEGUNDOS = 60.0
ESPERA_MAXIMA = 5.0
LIMITE_DIARIO_PADRAO = 12000
FETCH_LIMITE_MINUTO_PADRAO = 150
FETCH_LIMITE_DIA_PADRAO = 1000


def limite_por_minuto() -> int:
    try:
        return max(1, int(os.getenv("TINYFISH_REQUISICOES_POR_MINUTO", "30")))
    except ValueError:
        return 30


def limite_fetch_por_minuto() -> int:
    """Teto global de URLs do TinyFish Fetch por minuto."""
    try:
        return max(
            1,
            int(
                os.getenv(
                    "TINYFISH_FETCH_URLS_POR_MINUTO",
                    str(FETCH_LIMITE_MINUTO_PADRAO),
                )
            ),
        )
    except ValueError:
        return FETCH_LIMITE_MINUTO_PADRAO


def limite_fetch_por_dia() -> int:
    """Teto global de URLs do TinyFish Fetch por dia (Brasília)."""
    try:
        return max(
            1,
            int(
                os.getenv(
                    "TINYFISH_FETCH_URLS_POR_DIA",
                    str(FETCH_LIMITE_DIA_PADRAO),
                )
            ),
        )
    except ValueError:
        return FETCH_LIMITE_DIA_PADRAO


def limite_por_dia() -> int:
    """Teto diario de buscas ao TinyFish, compartilhado por todos.

    O dia e o de Brasilia: o contador zera a meia-noite local, que e o horario
    que a tela mostra.
    """
    try:
        return max(
            1, int(os.getenv("TINYFISH_REQUISICOES_POR_DIA", str(LIMITE_DIARIO_PADRAO)))
        )
    except ValueError:
        return LIMITE_DIARIO_PADRAO


def _dia_local(agora: float) -> str:
    """Dia do calendario de Brasilia para o instante informado."""
    return (
        datetime.fromtimestamp(agora, timezone.utc)
        .astimezone(datas.FUSO)
        .strftime("%Y-%m-%d")
    )


class StoreMemoria:
    """Janela deslizante em memoria, com relogio injetavel para os testes."""

    def __init__(self):
        self._eventos = defaultdict(deque)
        self._uso = defaultdict(int)
        self._dia = ("", "")
        self._dia_total = 0
        self._trava = threading.Lock()

    def reservar_dia(self, chave: str, agora: float) -> int:
        """Conta a requisicao do dia local e devolve o total de hoje."""
        dia = _dia_local(agora)
        with self._trava:
            if self._dia != (chave, dia):
                self._dia = (chave, dia)
                self._dia_total = 0
            self._dia_total += 1
            return self._dia_total

    def total_do_dia(self, chave: str, agora: float) -> int:
        """Quantas requisicoes ja foram contadas hoje, sem reservar nenhuma."""
        dia = _dia_local(agora)
        with self._trava:
            return self._dia_total if self._dia == (chave, dia) else 0

    def permitir(self, chave: str, limite: int, agora: float) -> float:
        """0 quando pode seguir; senao, quantos segundos faltam para liberar."""
        with self._trava:
            fila = self._eventos[chave]
            while fila and agora - fila[0] >= JANELA_SEGUNDOS:
                fila.popleft()
            if len(fila) < limite:
                fila.append(agora)
                return 0.0
            return max(0.01, fila[0] + JANELA_SEGUNDOS - agora)

    def registrar_uso(self, chave: str, agora: float) -> None:
        minuto = int(agora // 60)
        with self._trava:
            self._uso[minuto] += 1
            for antigo in [m for m in self._uso if m < minuto - 120]:
                self._uso.pop(antigo, None)

    def estatisticas(self, chave: str, agora: float) -> dict:
        minuto = int(agora // 60)
        with self._trava:
            valores = [self._uso.get(minuto - indice, 0) for indice in range(59, -1, -1)]
        return {"minutos": valores}


_SCRIPT = """
local chave = KEYS[1]
local agora = tonumber(ARGV[1])
local janela = tonumber(ARGV[2])
local limite = tonumber(ARGV[3])
local marca = ARGV[4]
redis.call('ZREMRANGEBYSCORE', chave, 0, agora - janela)
local total = redis.call('ZCARD', chave)
if total < limite then
  redis.call('ZADD', chave, agora, marca)
  redis.call('PEXPIRE', chave, math.floor(janela * 1000))
  return 0
end
local mais_antigo = redis.call('ZRANGE', chave, 0, 0, 'WITHSCORES')
if mais_antigo[2] then
  return math.max(0.01, tonumber(mais_antigo[2]) + janela - agora)
end
return janela
"""


class StoreRedis:
    """Mesma janela, compartilhada por todos os processos via Redis."""

    def __init__(self, cliente):
        self._cliente = cliente

    def reservar_dia(self, chave: str, agora: float) -> int:
        dia = _dia_local(agora)
        total = int(self._cliente.incr(f"{chave}:dia:{dia}") or 0)
        if total == 1:
            self._cliente.expire(f"{chave}:dia:{dia}", 90000)
        return total

    def total_do_dia(self, chave: str, agora: float) -> int:
        dia = _dia_local(agora)
        try:
            return int(self._cliente.get(f"{chave}:dia:{dia}") or 0)
        except Exception:
            logger.warning("Nao foi possivel ler o contador do dia no Redis")
            return 0

    def permitir(self, chave: str, limite: int, agora: float) -> float:
        marca = f"{agora:.6f}-{uuid.uuid4().hex[:8]}"
        espera = self._cliente.eval(
            _SCRIPT,
            1,
            chave,
            agora,
            JANELA_SEGUNDOS,
            limite,
            marca,
        )
        return float(espera or 0.0)

    def registrar_uso(self, chave: str, agora: float) -> None:
        minuto = int(agora // 60)
        try:
            pipe = self._cliente.pipeline()
            pipe.incr(f"{chave}:uso:{minuto}")
            pipe.expire(f"{chave}:uso:{minuto}", 7200)
            pipe.execute()
        except Exception:
            logger.warning("Nao foi possivel registrar o uso do limite no Redis")

    def estatisticas(self, chave: str, agora: float) -> dict:
        minuto = int(agora // 60)
        chaves = [f"{chave}:uso:{minuto - indice}" for indice in range(59, -1, -1)]
        try:
            valores = self._cliente.mget(chaves)
        except Exception:
            valores = [None] * len(chaves)
        return {"minutos": [int(valor or 0) for valor in valores]}


class StoreBanco:
    """Contador do dia no PostgreSQL; janela por minuto no store de sempre.

    O total do dia precisa valer para todos os processos e nao pode zerar no
    deploy, entao cada reserva vira uma linha da tabela `limite_uso_diario`.
    A janela de 60 s e as estatisticas continuam no Redis ou na memoria.
    """

    def __init__(self, base):
        self._base = base

    def reservar_dia(self, chave: str, agora: float) -> int:
        dia = _dia_local(agora)
        try:
            from app import db

            return db.reservar_uso_limite(chave, dia)
        except Exception:
            logger.warning(
                "Nao foi possivel contar o uso do dia no PostgreSQL; "
                "usando o contador local"
            )
            return self._base.reservar_dia(chave, agora)

    def total_do_dia(self, chave: str, agora: float) -> int:
        dia = _dia_local(agora)
        try:
            from app import db

            return db.uso_limite_do_dia(chave, dia)
        except Exception:
            logger.warning(
                "Nao foi possivel ler o uso do dia no PostgreSQL; "
                "usando o contador local"
            )
            return self._base.total_do_dia(chave, agora)

    def permitir(self, chave: str, limite: int, agora: float) -> float:
        return self._base.permitir(chave, limite, agora)

    def registrar_uso(self, chave: str, agora: float) -> None:
        self._base.registrar_uso(chave, agora)

    def estatisticas(self, chave: str, agora: float) -> dict:
        return self._base.estatisticas(chave, agora)


class Limitador:
    def __init__(
        self,
        store,
        *,
        chave="tinyfish",
        dormir=None,
        relogio=None,
        limite_minuto_fn=None,
    ):
        self._store = store
        self._chave = chave
        self._dormir = dormir or time.sleep
        self._relogio = relogio or time.time
        self._limite_minuto_fn = limite_minuto_fn or limite_por_minuto

    def reservar_dia(self) -> int:
        """Reserva uma requisicao no teto diario e devolve o total de hoje."""
        return self._store.reservar_dia(self._chave, self._relogio())

    def total_do_dia(self) -> int:
        """Uso de hoje sem reservar nada (a tela de limites le por aqui)."""
        return self._store.total_do_dia(self._chave, self._relogio())

    def aguardar(self) -> None:
        """Bloqueia ate haver vaga na janela; nunca dorme mais de 5 s de uma vez."""
        while True:
            agora = self._relogio()
            espera = self._store.permitir(
                self._chave, self._limite_minuto_fn(), agora
            )
            if espera <= 0:
                try:
                    self._store.registrar_uso(self._chave, agora)
                except Exception:
                    logger.warning("Nao foi possivel registrar o uso do limitador")
                return
            self._dormir(min(espera, ESPERA_MAXIMA))


_limitador: Limitador | None = None
_limitador_fetch: Limitador | None = None


def configurar(limitador: Limitador | None) -> None:
    """Troca o limitador em uso (testes e reinicializacao do processo)."""
    global _limitador, _limitador_fetch
    _limitador = limitador
    _limitador_fetch = None


def _construir(chave="tinyfish", limite_minuto_fn=None) -> Limitador:
    url = os.getenv("REDIS_URL", "").strip()
    base = None
    if url:
        try:
            import redis

            cliente = redis.Redis.from_url(
                url, socket_timeout=2, socket_connect_timeout=2
            )
            cliente.ping()
            base = StoreRedis(cliente)
        except Exception:
            logger.warning(
                "Redis indisponivel para o limite global; usando janela local"
            )
    if base is None:
        base = StoreMemoria()
    return Limitador(
        StoreBanco(base), chave=chave, limite_minuto_fn=limite_minuto_fn
    )


def obter() -> Limitador:
    global _limitador
    if _limitador is None:
        _limitador = _construir()
    return _limitador


def aguardar_tinyfish() -> None:
    obter().aguardar()


def reservar_dia_tinyfish() -> int:
    """Conta uma busca no teto diario; quem chama compara com `limite_por_dia`."""
    return obter().reservar_dia()


def uso_do_dia() -> int:
    """Quantas buscas o app ja contou hoje, sem consultar o provedor."""
    try:
        return obter().total_do_dia()
    except Exception:
        logger.warning("Nao foi possivel ler o uso do dia do TinyFish")
        return 0


def obter_fetch() -> Limitador:
    """Limitador separado do TinyFish Fetch (conta URLs, nao chamadas)."""
    global _limitador_fetch
    if _limitador_fetch is None:
        _limitador_fetch = _construir(
            chave="tinyfish_fetch", limite_minuto_fn=limite_fetch_por_minuto
        )
    return _limitador_fetch


def aguardar_tinyfish_fetch(quantidade: int = 1) -> None:
    """Fila do Fetch: reserva uma vaga por URL na janela global."""
    limitador = obter_fetch()
    for _ in range(max(1, int(quantidade or 1))):
        limitador.aguardar()


def reservar_dia_tinyfish_fetch(quantidade: int = 1) -> int:
    """Conta URLs no teto diario do Fetch e devolve o total de hoje."""
    limitador = obter_fetch()
    total = 0
    for _ in range(max(1, int(quantidade or 1))):
        total = limitador.reservar_dia()
    return total


def uso_do_dia_fetch() -> int:
    """URLs do Fetch ja contadas hoje, sem chamar o provedor."""
    try:
        return obter_fetch().total_do_dia()
    except Exception:
        logger.warning("Nao foi possivel ler o uso do dia do TinyFish Fetch")
        return 0


def _estatisticas_de(limitador: Limitador, limite: int) -> dict:
    """Minuto atual, pico e total da ultima hora de um limitador."""
    try:
        dados = limitador._store.estatisticas(limitador._chave, time.time())
        minutos = list(dados.get("minutos") or [])
    except Exception:
        logger.warning("Nao foi possivel ler as estatisticas do limitador")
        minutos = []
    agora = time.time()
    minuto_atual = int(agora // 60)
    # Os rotulos sao o horario de Brasilia daquele minuto, sem rotular o fuso.
    rotulos = [
        datetime.fromtimestamp((minuto_atual - indice) * 60, timezone.utc)
        .astimezone(datas.FUSO)
        .strftime("%H:%M")
        for indice in range(len(minutos) - 1, -1, -1)
    ]
    return {
        "limite": limite,
        "minutos": list(zip(rotulos, minutos)),
        "ultimo_minuto": minutos[-1] if minutos else 0,
        "pico": max(minutos) if minutos else 0,
        "total_60min": sum(minutos),
    }


def estatisticas() -> dict:
    """Uso do limite de 30/min: minuto atual, pico e total da ultima hora."""
    return _estatisticas_de(obter(), limite_por_minuto())


def estatisticas_fetch() -> dict:
    """Uso do limite de URLs/min do Fetch, no mesmo formato do Search."""
    return _estatisticas_de(obter_fetch(), limite_fetch_por_minuto())
