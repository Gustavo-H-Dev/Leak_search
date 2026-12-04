"""Datas e horas que aparecem no site, sempre no horário de Brasília.

O banco guarda tudo em UTC; quem lê a tela é brasileira, então a conversão
acontece só na hora de mostrar. O fuso não é escrito na interface: o horário
aparece sozinho, sem "UTC" e sem "GMT-3".
"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

FUSO = ZoneInfo("America/Sao_Paulo")
FORMATO_PADRAO = "%d/%m/%Y %H:%M"


def para_local(valor) -> datetime | None:
    """Converte texto ISO, datetime ou epoch (UTC) para o fuso de Brasília."""
    if valor is None:
        return None
    if isinstance(valor, datetime):
        momento = valor
    elif isinstance(valor, (int, float)):
        momento = datetime.fromtimestamp(valor, timezone.utc)
    else:
        texto = str(valor).strip()
        if not texto:
            return None
        try:
            momento = datetime.fromisoformat(texto.replace("Z", "+00:00"))
        except ValueError:
            return None
    # Datas sem fuso (as antigas do banco) são UTC, como todo o resto.
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(FUSO)


def formatar(valor, formato: str = FORMATO_PADRAO) -> str:
    """Filtro `quando` das telas: vazio quando o valor não é uma data."""
    momento = para_local(valor)
    return momento.strftime(formato) if momento else ""


def formatar_data(valor) -> str:
    """Filtro `quando_dia`: só o dia, no fuso local."""
    return formatar(valor, "%d/%m/%Y")


def agora() -> datetime:
    return datetime.now(timezone.utc).astimezone(FUSO)


def inicio_do_dia() -> datetime:
    """Meia-noite de Brasília, devolvida no mesmo instante em UTC."""
    return agora().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(
        timezone.utc
    )
