"""Fluxo unico de busca: Instagram primeiro, provedor de texto depois."""

import logging
import os
from datetime import datetime, timezone

from app import db
from app.core import (
    busca_imagem,
    busca_provedores,
    consentimento,
    consultas_vazamento,
    dominios_suspeitos,
    escalada_busca,
    estrategias_busca,
    instagram,
    perfis_monitorados,
    pontuacao,
    serpapi,
    telegram,
    tinyfish,
    tipo_fonte,
    variantes_nome,
)

logger = logging.getLogger(__name__)
CHAVE_PERFIL_INSTAGRAM = "perfil_instagram"


def _consultas_por_execucao(limite: int | None) -> int:
    if limite:
        return max(1, int(limite))
    try:
        return max(1, int(db.obter_configuracao("busca_maxima_consultas", "18")))
    except (TypeError, ValueError):
        return 18


def registrar_perfil_instagram(criadora_id: int, handle: str, perfil: dict) -> list[str]:
    """Guarda bio, arrobas descobertos e links do perfil para a classificacao.

    Os links citados na bio (site proprio, linktree, loja) viram paginas
    oficiais automaticas, sem a criadora precisar cadastrar nada.
    """
    bio = (perfil or {}).get("biografia", "") or ""
    for item in instagram.extrair_arrobas(bio, handle):
        db.salvar_arroba_descoberto(
            criadora_id,
            item.get("plataforma", ""),
            item["arroba"],
            item.get("origem", ""),
        )
    links = instagram.extrair_links(bio)
    # Os links da bio entram em pagina_oficial: a pontuacao le uma fonte so.
    for link in links:
        try:
            perfis_monitorados.salvar_pagina(criadora_id, link)
        except ValueError:
            continue
    db.salvar_snapshot_busca(
        criadora_id,
        CHAVE_PERFIL_INSTAGRAM,
        {
            "handle": handle,
            "nome": (perfil or {}).get("nome", ""),
            "bio": bio[:4000],
            "links": links,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        },
    )
    return links


def _arrobas_da_criadora(criadora: dict) -> list[str]:
    propria = (criadora.get("public_handle") or "").strip().lstrip("@")
    arrobas = [propria] if propria else []
    for item in db.listar_arrobas_descobertos(criadora["id"]):
        arroba = (item.get("arroba") or "").strip().lstrip("@")
        if arroba and arroba.lower() not in {a.lower() for a in arrobas}:
            arrobas.append(arroba)
    return arrobas


def _passo_instagram(criadora: dict) -> tuple[str, bool]:
    """Roda o Instagram (respeitando o cache de 24 h).

    Devolve (erro, arroba_invalida). O @ vem do Instagram que a criadora
    cadastrou; `public_handle` só entra quando não há perfil monitorado.
    `arroba_invalida` interrompe a busca apenas quando esse @ é a única fonte
    das consultas: com perfis monitorados as consultas saem deles, então a
    busca de texto segue mesmo sem o Instagram.
    """
    criadora_id = criadora["id"]
    handle = (
        perfis_monitorados.arroba_instagram(criadora_id)
        or (criadora.get("public_handle") or "")
    ).strip().lstrip("@")
    erro_instagram = ""
    arroba_invalida = False
    if handle and db.deve_buscar_instagram(criadora["id"]):
        try:
            dados = instagram.buscar_perfil(handle)
        except instagram.PerfilInstagramNaoEncontrado as erro:
            erro_instagram = str(erro)
            arroba_invalida = not perfis_monitorados.arrobas_monitoradas(criadora_id)
            logger.warning("Perfil do Instagram nao existe: %s", erro)
        except instagram.BuscaInstagramIndisponivel as erro:
            erro_instagram = str(erro)
            logger.warning(
                "Instagram indisponivel para %s: %s", criadora["id"], erro
            )
        except Exception:
            erro_instagram = "Falha inesperada na busca do Instagram."
            logger.exception("Falha inesperada na busca do Instagram")
        else:
            perfil = dados["perfil"]
            registrar_perfil_instagram(criadora["id"], handle, perfil)
            try:
                posts = instagram.montar_posts(handle, dados["posts"])
            except instagram.BuscaInstagramIndisponivel as erro:
                erro_instagram = str(erro)
                logger.warning("Instagram sem postagens utilizaveis: %s", erro)
            else:
                db.salvar_postagens_instagram(criadora["id"], posts)
                db.registrar_busca_instagram(criadora["id"])
    return erro_instagram, arroba_invalida


def dados_do_perfil(criadora: dict) -> tuple[list[str], list[str], list[str]]:
    """Arrobas e variantes da criadora, mais as paginas oficiais automaticas.

    Contas que ainda nao passaram pelo onboarding continuam usando o @ do
    cadastro e os arrobas descobertos, para a busca delas nao quebrar.
    """
    criadora_id = criadora["id"]
    arrobas = perfis_monitorados.arrobas_monitoradas(criadora_id)
    if not arrobas:
        arrobas = _arrobas_da_criadora(criadora)
    variantes = perfis_monitorados.variantes_para_pontuar(criadora_id)
    paginas = perfis_monitorados.paginas_para_ignorar(criadora_id)
    return arrobas, variantes, paginas


def executar(
    criadora: dict,
    provedor: str,
    *,
    termos,
    sites,
    limite: int | None = None,
    engine: str = "google",
    parametros: dict | None = None,
    consultas=None,
    execucao_id: int | None = None,
    estrategia: dict | None = None,
    modo: str = "",
    progresso=None,
    primeira_busca: bool = False,
) -> dict:
    """Executa a busca completa e devolve o resumo final da execucao.

    `execucao_id` permite reaproveitar a linha ja criada pela fila (status
    'na_fila' -> 'rodando'); sem ele, a execucao e criada aqui, como antes.
    `progresso`, quando informado, recebe (etapa, concluidas, total, resultados)
    a cada etapa concluida, para a pagina acompanhar a busca em andamento.
    """
    # SQLite devolve sqlite3.Row (sem .get); o fluxo usa dicionario.
    criadora = dict(criadora)
    criadora_id = criadora["id"]
    conta = db.dados_estrategia_do_usuario(criadora_id)
    base_config = estrategias_busca.normalizar_config(estrategia) if estrategia else None
    modo = modo or db.modo_busca_da_conta(criadora_id)
    # Uma escalada agendada vale para esta execução só: inicial, outra
    # estratégia ou variações de conteúdo ligadas apenas agora (card 11).
    pendente = db.consumir_escalada_pendente(criadora_id) if base_config else {}
    if pendente.get("acao") == "varredura_inicial":
        modo = "inicial"
    elif pendente.get("acao") == "outra_estrategia":
        alternativa = db.obter_estrategia_busca(pendente.get("estrategia_id") or 0)
        if alternativa:
            base_config = alternativa["config"]
    config = (
        estrategias_busca.config_efetiva(base_config, modo) if base_config else None
    )
    if config and pendente.get("acao") == "variacoes":
        if "M3" not in config["modelos"]:
            config = {**config, "modelos": [*config["modelos"], "M3"]}
    if config:
        termos = config["termos"]
        sites = config["sites"]
        total_consultas = config["maximo_consultas"]
        limiar_revisao = config["limiar_revisao"]
        limiar_vazamento = config["limiar_vazamento"]
    else:
        total_consultas = _consultas_por_execucao(limite)
        limiar_revisao = pontuacao.limiar_revisao()
        limiar_vazamento = pontuacao.limiar_vazamento()
    if execucao_id is None:
        execucao_id = db.criar_busca_execucao(criadora_id, provedor, termos)
    try:
        db.registrar_modo_execucao(execucao_id, modo)
    except Exception:
        logger.exception("Falha ao registrar o modo da execução")

    def avisar(etapa, concluidas=0, total=0, resultados=0):
        if progresso is None:
            return
        try:
            progresso(etapa, concluidas, total, resultados)
        except Exception:
            logger.exception("Falha ao registrar o progresso da busca")

    avisar("Consultando o Instagram")

    nome = (criadora.get("public_name") or "").strip()
    etapa_consumo = "Primeira busca" if primeira_busca else "Busca agendada"
    instagram_serpapi = 0
    try:
        handle_instagram = (
            perfis_monitorados.arroba_instagram(criadora_id)
            or (criadora.get("public_handle") or "")
        ).strip().lstrip("@")
        if (
            handle_instagram
            and db.deve_buscar_instagram(criadora_id)
            and os.getenv("SERPAPI_API_KEY", "").strip()
        ):
            instagram_serpapi = 1
    except Exception:
        instagram_serpapi = 0
    erro_instagram, arroba_invalida = _passo_instagram(criadora)
    arrobas, variantes, paginas_oficiais = dados_do_perfil(criadora)
    nome_base = variantes_nome.nome_base(arrobas)
    if consultas is None:
        if base_config:
            planos = estrategias_busca.gerar_planos(
                base_config,
                arrobas,
                nome,
                modo=modo,
                perfil_nome=conta["perfil_nome"],
                termos_exclusao=conta["termos_exclusao"],
                termos_contexto=conta["termos_contexto"],
            )
        else:
            planos = consultas_vazamento.gerar_consultas_priorizadas(
                arrobas,
                termos,
                sites,
                total_consultas,
                nome=nome,
                focos=db.dominios_foco(),
            )
    else:
        planos = [
            {"modelo": "manual", "consulta": consulta, "parametros": {}}
            for consulta in list(consultas)[:total_consultas]
        ]
    # Busca por imagem: onde as fotos dela já apareceram. Só a SerpApi tem
    # Lens, então a etapa depende da chave dela, não do provedor de texto: o
    # texto roda no TinyFish e a imagem continua no SerpAPI, sem misturar cotas.
    tem_lens = provedor == "serpapi" or (
        provedor != "telegram" and busca_provedores.configurado("serpapi")
    )
    planos_imagem = []
    if tem_lens and (not config or config["busca_imagem"]):
        try:
            if config:
                planos_imagem = busca_imagem.planos(
                    criadora_id, limite=config["busca_imagem_limite"]
                )
            else:
                planos_imagem = busca_imagem.planos(criadora_id)
        except Exception:
            logger.exception("Falha ao montar a busca por imagem")

    consultas = [plano["consulta"] for plano in planos]

    resumo = {
        "execucao_id": execucao_id,
        "provedor": provedor,
        "modo": modo,
        "estrategia_id": int((estrategia or {}).get("id") or 0),
        "estrategia_nome": (estrategia or {}).get("nome", ""),
        "escalada": pendente.get("acao", ""),
        "arrobas": arrobas,
        "consultas": consultas,
        "total_resultados": 0,
        "unicos": 0,
        "novos": 0,
        "atualizados": 0,
        "descartados": 0,
        "omitidos": 0,
        "oficiais": 0,
        "duplicados": 0,
        "nota_minima": limiar_revisao,
        "erros": [],
        "por_consulta": [],
        "erro_instagram": erro_instagram,
        "variantes": variantes,
        "nome_base": nome_base,
        "grupos": 0,
        "dominios_sugeridos": 0,
        "etapas_puladas": [],
        "por_provedor": {},
        "chamadas_por_provedor": {},
    }

    def _registrar_consumo_da_etapa(chamadas: dict | None = None) -> None:
        chamadas = chamadas or {}
        try:
            db.registrar_consumo_api(
                criadora_id,
                etapa_consumo,
                "serpapi",
                int(chamadas.get("serpapi", 0) or 0) + instagram_serpapi,
            )
            db.registrar_consumo_api(
                criadora_id,
                etapa_consumo,
                "tinyfish_search",
                int(chamadas.get("tinyfish", 0) or 0),
            )
        except Exception:
            logger.warning("Falha ao registrar o consumo da busca", exc_info=True)

    if arroba_invalida:
        _registrar_consumo_da_etapa()
        mensagem = erro_instagram or (
            "O Instagram nao encontrou o @ cadastrado. Corrija o perfil de busca."
        )
        db.atualizar_busca_execucao(
            execucao_id,
            status="erro",
            erro_instagram=erro_instagram,
            erro=mensagem,
            resumo=resumo,
        )
        resumo["erro"] = mensagem
        return resumo

    if not consultas:
        _registrar_consumo_da_etapa()
        mensagem = (
            "Nenhuma consulta pode ser montada: cadastre o @ no perfil de busca."
        )
        db.atualizar_busca_execucao(
            execucao_id,
            status="erro",
            erro_instagram=erro_instagram,
            erro=mensagem,
            resumo=resumo,
        )
        resumo["erro"] = mensagem
        return resumo

    encontrados = []
    falhas = 0
    urls_de_imagem: set[str] = set()
    origem_consulta: dict[str, tuple[int | None, int]] = {}
    todos_planos = planos + planos_imagem

    # A pontuacao e o salvamento acontecem consulta a consulta: se a busca cair
    # no meio, o que ja foi encontrado continua na Revisao.
    contexto_dominios = dominios_suspeitos.contexto_aprovado()
    contexto_fonte = db.contexto_tipo_fonte(criadora_id)
    conhece_antes = db.urls_conhecidas(criadora_id)
    unicos: dict[str, object] = {}
    situacao_por_url: dict[str, str] = {}
    chaves_vistas: set[str] = set()
    candidatos_por_log: dict[int, int] = {}
    # Dominios que o operador escolheu omitir das buscas. Sem escolha, nada
    # e omitido; todas as plataformas aparecem na lista de dominios.
    dominios_omitidos = set(db.listar_dominios_ignorados()) | set(
        dominios_suspeitos.dominios_ignorados()
    )
    dominios_vistos: dict[str, list[dict]] = {}
    dominios_novos: set[str] = set()
    urls_dos_dominios: set[str] = set()
    urls_omitidas: set[str] = set()

    def _dominio_omitido(dominio: str) -> bool:
        if not dominio:
            return False
        return any(
            dominio == item or dominio.endswith(f".{item}")
            for item in dominios_omitidos
            if item
        )

    def _registrar_dominios_vistos() -> None:
        if not dominios_novos:
            return
        lote_dominios = [
            {"dominio": dominio, **amostra}
            for dominio in dominios_novos
            for amostra in dominios_vistos.get(dominio, [])
        ]
        dominios_novos.clear()
        try:
            sugestoes = dominios_suspeitos.registrar_dominios_resultados(
                execucao_id,
                lote_dominios,
                arrobas=arrobas,
                variantes=variantes,
                nome_base=nome_base,
            )
            resumo["dominios_sugeridos"] += len(sugestoes)
        except Exception:
            logger.exception("Falha ao registrar os dominios vistos na busca")

    def _situacao_da_avaliacao(avaliacao, origem_imagem):
        if avaliacao["classificacao"] == "oficial":
            return "oficial"
        # Sem @, nome, variante ou imagem da criadora o resultado nao entra na
        # fila: dominio conhecido e palavra generica sozinhos nao ligam o
        # resultado a ela (era o caso dos albuns genericos de hospedagem).
        if not avaliacao.get("sinal_identidade"):
            return "descartado"
        # A mesma foto achada pelo Lens entra mesmo com a nota do texto abaixo
        # do corte: sem os +35, quem decide e a validacao por imagem, e o item
        # vai para a mesma fila (nada de fila separada).
        if avaliacao["nota"] < resumo["nota_minima"] and not origem_imagem:
            return "descartado"
        return "salvo"

    def _persistir_lote(lote):
        """Avalia e salva na Revisao os candidatos novos de uma consulta."""
        para_salvar = []
        reavaliados = 0
        logs_tocados = set()
        for candidato, log_id, posicao, origem_imagem in lote:
            url = candidato.url
            fonte = tipo_fonte.classificar(url, **contexto_fonte)
            avaliacao = pontuacao.avaliar(
                url,
                candidato.titulo,
                candidato.trecho,
                arrobas=arrobas,
                dominios_vazamento=sites,
                paginas_oficiais=paginas_oficiais,
                nome=nome,
                variantes=variantes,
                nome_base=nome_base,
                dominios_aprovados=contexto_dominios["vazamento"],
                tipos_aprovados=contexto_dominios["tipos"],
                origem_imagem=origem_imagem,
                tipo_fonte=fonte["tipo_fonte"],
                uso_misto=candidato.dominio in contexto_fonte["uso_misto"],
                termos_exclusao=conta["termos_exclusao"],
                termos_contexto=conta["termos_contexto"],
                limiar_revisao=limiar_revisao,
                limiar_vazamento=limiar_vazamento,
            )
            situacao = _situacao_da_avaliacao(avaliacao, origem_imagem)
            anterior = situacao_por_url.get(url)
            if anterior == situacao:
                if situacao != "salvo" or not origem_imagem:
                    continue
                # Ja estava salvo pelo texto; a imagem atualiza a nota.
                reavaliados += 1
            else:
                if anterior == "oficial":
                    resumo["oficiais"] -= 1
                elif anterior == "descartado":
                    resumo["descartados"] -= 1
                if situacao == "oficial":
                    resumo["oficiais"] += 1
                    situacao_por_url[url] = situacao
                    continue
                if situacao == "descartado":
                    resumo["descartados"] += 1
                    situacao_por_url[url] = situacao
                    continue
                situacao_por_url[url] = "salvo"
                chave = pontuacao.chave_grupo(url)
                if chave:
                    chaves_vistas.add(chave)
                log_do_item, _ = origem_consulta.get(url, (log_id, posicao))
                if log_do_item:
                    candidatos_por_log[log_do_item] = (
                        candidatos_por_log.get(log_do_item, 0) + 1
                    )
                    logs_tocados.add(log_do_item)
            log_do_item, posicao_item = origem_consulta.get(url, (log_id, posicao))
            chave = pontuacao.chave_grupo(url)
            para_salvar.append(
                {
                    "url_normalizada": url,
                    "dominio": candidato.dominio,
                    "titulo": candidato.titulo,
                    "trecho": candidato.trecho,
                    "miniatura_url": candidato.miniatura_url,
                    "provedor": candidato.provedor,
                    "origem": candidato.dominio,
                    "nota": avaliacao["nota"],
                    "motivos": avaliacao["motivos"],
                    "classificacao": avaliacao["classificacao"],
                    "resposta_bruta": candidato.resposta_bruta,
                    "chave_grupo": chave,
                    "consulta_log_id": log_do_item,
                    "posicao_busca": posicao_item,
                    "tipo_fonte": fonte,
                }
            )
        if para_salvar:
            novos_lote, atualizados_lote = db.salvar_candidatos_busca(
                criadora_id, execucao_id, para_salvar
            )
            resumo["novos"] += novos_lote
            # A URL reavaliada pela imagem ja estava salva nesta busca; o
            # banco a conta como atualizada de novo, entao desfaz essa soma.
            resumo["atualizados"] += max(0, atualizados_lote - reavaliados)
        for log_id in logs_tocados:
            try:
                db.definir_candidatos_consulta_log(
                    log_id, candidatos_por_log.get(log_id, 0)
                )
            except Exception:
                logger.exception(
                    "Falha ao fechar o rendimento da consulta %s", log_id
                )

    for indice, plano in enumerate(todos_planos, start=1):
        if provedor == "telegram":
            # Sem buscador externo: o passo do Telegram le os canais monitorados.
            break
        consulta = plano["consulta"]
        imagem = plano.get("imagem_url") or ""
        # A consulta de imagem é sempre do SerpAPI, mesmo com o texto no
        # TinyFish; a cota contada no resumo tem de refletir isso.
        provedores_consulta = ["serpapi"] if imagem else [provedor]
        if not imagem and provedor == estrategias_busca.PROVEDOR_PARALELO:
            provedores_consulta = [
                nome
                for nome in busca_provedores.PROVEDORES_TEXTO
                if busca_provedores.configurado(nome)
            ] or [provedor]
        chamadas = len(provedores_consulta)
        for nome_provedor in provedores_consulta:
            resumo["chamadas_por_provedor"][nome_provedor] = (
                resumo["chamadas_por_provedor"].get(nome_provedor, 0) + 1
            )
        try:
            if imagem:
                resultados = busca_provedores.buscar_imagem(imagem)
            elif provedor == estrategias_busca.PROVEDOR_PARALELO:
                resultados, erros_paralelo = busca_provedores.buscar_paralelo(
                    consulta,
                    provedores_consulta,
                    engine=engine,
                    parametros=parametros,
                )
                if erros_paralelo:
                    falhas += 1
                    resumo["erros"].extend(
                        f"{consulta[:100]}: {erro}" for erro in erros_paralelo
                    )
            else:
                opcoes_busca = {"engine": engine, "parametros": parametros}
                if not imagem:
                    def _progresso_pagina(
                        feitas,
                        paginas,
                        _consulta=consulta,
                        _indice=indice,
                    ):
                        # A barra avanca dentro da consulta, pagina a pagina.
                        if not paginas:
                            return
                        fracao = max(0.0, min(1.0, feitas / paginas))
                        avisar(
                            f"{_consulta} (página {feitas} de {paginas})",
                            _indice - 1 + fracao,
                            len(todos_planos),
                            len(encontrados),
                        )

                    opcoes_busca["progresso"] = _progresso_pagina
                resultados = busca_provedores.buscar(
                    provedor,
                    consulta,
                    **opcoes_busca,
                )
        except serpapi.SemResultados:
            resultados = []
        except (serpapi.ErroSerpApi, tinyfish.ErroTinyFish) as erro:
            falhas += 1
            resumo["erros"].append(f"{consulta[:120]}: {erro}")
            resultados = []
        try:
            parametros_log = dict(plano.get("parametros") or {})
            parametros_log["provedores"] = provedores_consulta
            log_id = db.registrar_consulta_log(
                execucao_id,
                plano["modelo"],
                consulta,
                parametros_log,
                [
                    {"url": candidato.url, "posicao": posicao}
                    for posicao, candidato in enumerate(resultados, start=1)
                ],
                resultados[0].resposta_bruta if resultados else {},
                estrategia_id=int((estrategia or {}).get("id") or 0),
                estrategia_nome=(estrategia or {}).get("nome", ""),
                provedor=",".join(provedores_consulta),
                modo=modo,
                chamadas=chamadas,
                resultados=len(resultados),
                escalada=pendente.get("acao", ""),
            )
        except Exception:
            logger.exception("Falha ao registrar a consulta no log")
            log_id = None
        lote = []
        for posicao, candidato in enumerate(resultados, start=1):
            origem_consulta.setdefault(candidato.url, (log_id, posicao))
            for nome_provedor in candidato.provedores or (candidato.provedor,):
                resumo["por_provedor"][nome_provedor] = (
                    resumo["por_provedor"].get(nome_provedor, 0) + 1
                )
            dominio_candidato = (candidato.dominio or "").strip().lower()
            if not dominio_candidato:
                dominio_candidato = pontuacao.dominio_de(candidato.url)
            if candidato.url not in urls_dos_dominios:
                urls_dos_dominios.add(candidato.url)
                if dominio_candidato:
                    dominios_vistos.setdefault(dominio_candidato, []).append(
                        {
                            "url": candidato.url,
                            "titulo": candidato.titulo,
                            "trecho": candidato.trecho,
                        }
                    )
                    dominios_novos.add(dominio_candidato)
            # Dominio que o operador escolheu omitir: nao entra na Revisao.
            if _dominio_omitido(dominio_candidato):
                if candidato.url not in urls_omitidas:
                    urls_omitidas.add(candidato.url)
                    resumo["omitidos"] += 1
                continue
            imagem_nova = False
            if imagem:
                imagem_nova = candidato.url not in urls_de_imagem
                urls_de_imagem.add(candidato.url)
            if candidato.url in unicos:
                resumo["duplicados"] += 1
                if imagem and imagem_nova:
                    # A URL ja tinha sido pontuada pelo texto; a imagem agora
                    # entra na avaliacao dela.
                    log_origem, pos_origem = origem_consulta.get(
                        candidato.url, (log_id, posicao)
                    )
                    lote.append(
                        (unicos[candidato.url], log_origem, pos_origem, True)
                    )
                continue
            unicos[candidato.url] = candidato
            lote.append((candidato, log_id, posicao, bool(imagem)))
        resumo["por_consulta"].append(
            {
                "consulta": consulta,
                "modelo": plano["modelo"],
                "resultados": len(resultados),
            }
        )
        resumo["total_resultados"] += len(resultados)
        encontrados.extend(resultados)
        try:
            _persistir_lote(lote)
        except Exception as erro:
            logger.exception(
                "Falha ao salvar os resultados da consulta %r", consulta
            )
            falhas += 1
            resumo["erros"].append(
                f"{consulta[:120]}: falha ao salvar resultados: {erro}"
            )
        # Tudo o que veio nesta consulta entra na lista de dominios, mesmo que
        # tenha sido descartado, oficial ou omitido.
        _registrar_dominios_vistos()
        avisar(consulta, indice, len(todos_planos), len(encontrados))

    _registrar_consumo_da_etapa(resumo.get("chamadas_por_provedor"))
    avisar("Pontuando e salvando os resultados", len(planos), len(planos), len(encontrados))

    resumo["unicos"] = len(unicos)
    # Todo canal t.me que apareceu no resultado entra em Sites de vazamento
    # como 'novo'; quem decide monitorar e o operador.
    try:
        resumo["canais_telegram"] = telegram.registrar_canais_dos_resultados(
            list(unicos.values())
        )
    except Exception:
        logger.exception("Falha ao registrar canais do Telegram encontrados")
        resumo["canais_telegram"] = 0
    resumo["grupos"] = len(chaves_vistas)

    # Provedor Telegram: com 'telegram' le so os canais monitorados; com
    # 'todos' roda depois dos buscadores de texto, se o Telegram estiver ativo.
    if provedor == "telegram" or (
        provedor == estrategias_busca.PROVEDOR_PARALELO and telegram.ativo()
    ):
        try:
            resultado_telegram = telegram.processar_para_criadora(
                criadora_id, execucao_id=execucao_id
            )
        except Exception:
            logger.exception("Falha no passo do Telegram")
            resultado_telegram = {
                "ok": False,
                "motivo": "Falha inesperada no passo do Telegram.",
                "canais": 0,
                "posts": 0,
                "novos": 0,
                "atualizados": 0,
                "erros": [],
            }
        resumo["telegram"] = {
            "ok": bool(resultado_telegram.get("ok")),
            "motivo": resultado_telegram.get("motivo", ""),
            "canais": int(resultado_telegram.get("canais") or 0),
            "posts": int(resultado_telegram.get("posts") or 0),
            "novos": int(resultado_telegram.get("novos") or 0),
            "atualizados": int(resultado_telegram.get("atualizados") or 0),
        }
        resumo["novos"] += resumo["telegram"]["novos"]
        resumo["atualizados"] += resumo["telegram"]["atualizados"]
        if resultado_telegram.get("motivo"):
            resumo["erros"].append(
                f"Telegram: {resultado_telegram.get('motivo')}"
            )
        for erro_telegram in resultado_telegram.get("erros") or []:
            resumo["erros"].append(f"Telegram: {erro_telegram}")

    # V2: o texto reuniu; agora a imagem de cada candidato entra na fila. Só
    # processa quando o coletor está ligado, a criadora consentiu e a estratégia
    # mantém o pós-busca ligado.
    if config and not config["pos_busca_imagens"]:
        resumo["imagens_enfileiradas"] = 0
        resumo["imagens_processadas"] = 0
    else:
        try:
            from app.core import candidatos_imagem

            resumo["imagens_enfileiradas"] = candidatos_imagem.enfileirar_da_execucao(
                criadora_id, execucao_id
            )
            resumo["imagens_processadas"] = candidatos_imagem.processar_pendentes(
                criadora_id
            )["processados"]
        except Exception:
            logger.exception("Falha ao enfileirar as imagens dos candidatos")
            resumo["imagens_enfileiradas"] = 0
            resumo["imagens_processadas"] = 0

    # V3: texto reúne, imagem valida. Calcula a faixa de quem ainda não tem.
    if config and not config["pos_busca_validacao"]:
        resumo["avaliacoes_imagem"] = 0
    else:
        try:
            from app.core import validacao_imagem

            resumo["avaliacoes_imagem"] = validacao_imagem.avaliar_pendentes(
                criadora_id
            )["avaliados"]
            # Receita "Homônimo famoso": sem imagem validada nada é marcado
            # como provável vazamento (card 06).
            if config and config["exigir_validacao_imagem"]:
                resumo["rebaixados_sem_imagem"] = db.rebaixar_sem_imagem_validada(
                    execucao_id, criadora_id
                )
        except Exception:
            logger.exception("Falha ao avaliar as imagens dos candidatos")
            resumo["avaliacoes_imagem"] = 0

    # Card 08: rosto/biometria só com os dois consentimentos vigentes,
    # conferidos na execução (não no cadastro). Sem eles, o passo é pulado e
    # fica registrado no histórico da busca.
    try:
        rosto_autorizado = consentimento.exige_consentimento(
            criadora_id, "imagem"
        ) and consentimento.exige_consentimento(criadora_id, "biometria")
    except Exception:
        logger.exception("Falha ao conferir o consentimento de biometria")
        rosto_autorizado = False
    resumo["rosto_autorizado"] = rosto_autorizado
    if config and config["pos_busca_validacao"] and not rosto_autorizado:
        resumo["etapas_puladas"].append(
            "Validação por rosto: pulado: sem autorização"
        )
    elif config and config["pos_busca_validacao"]:
        # Fica registrado quando o rosto foi usado, com a versão do termo.
        try:
            registro = consentimento.avaliar(criadora_id, "biometria").get(
                "registro"
            ) or {}
            db.registrar_auditoria(
                "biometria_usada",
                alvo_tipo="consentimento",
                alvo_id=str(registro.get("id") or ""),
                detalhe=(
                    "Validação por rosto usada na execução "
                    f"{execucao_id}; termo {registro.get('versao_texto') or 'n/d'}."
                ),
                em_nome_de=criadora_id,
                resultado="usado",
            )
        except Exception:
            logger.exception("Falha ao auditar o uso de biometria")

    # Fase 5D: gera a impressao de metadados e compara os candidatos novos com
    # os itens ja confirmados/removidos da mesma criadora. Nada e enviado.
    if config and not config["pos_busca_reuploads"]:
        resumo["possiveis_reuploads"] = 0
    else:
        try:
            from app.core import reupload

            reupload.garantir_impressoes(criadora_id, execucao_id=execucao_id)
            resumo["possiveis_reuploads"] = reupload.detectar_reuploads(execucao_id)
        except Exception:
            logger.exception("Falha ao detectar possiveis reuploads")
            resumo["possiveis_reuploads"] = 0

    # Sugere dominios novos para revisao humana; nunca aprova sozinho.
    try:
        resumo["dominios_sugeridos"] += len(
            dominios_suspeitos.avaliar_dominios(
                execucao_id,
                arrobas=arrobas,
                variantes=variantes,
                nome_base=nome_base,
            )
        )
    except Exception:
        logger.exception("Falha ao avaliar dominios suspeitos da execucao")

    if not encontrados and falhas == len(consultas):
        resumo["erro"] = resumo["erros"][0] if resumo["erros"] else "A busca falhou."
        db.atualizar_busca_execucao(
            execucao_id,
            status="erro",
            erro_instagram=erro_instagram,
            erro=resumo["erro"],
            resumo=resumo,
        )
        return resumo

    # A varredura inicial acontece uma vez por conta; depois a conta entra no
    # monitoramento contínuo sozinha (card 09).
    if modo == "inicial":
        try:
            db.concluir_varredura_inicial(criadora_id, execucao_id)
            resumo["varredura_inicial_concluida"] = True
        except Exception:
            logger.exception("Falha ao registrar a varredura inicial")

    # Escalada (card 11): decide e deixa a próxima execução marcada. Nunca
    # avalia de novo dentro de uma execução que já é escalada.
    decisao = escalada_busca.avaliar_e_agendar(
        criadora_id,
        resumo,
        base_config,
        execucao_id=execucao_id,
        modo=modo,
        escalada=bool(pendente),
    )
    if decisao:
        resumo["escalada_agendada"] = decisao

    db.atualizar_busca_execucao(
        execucao_id,
        status="concluida",
        erro_instagram=erro_instagram,
        resumo=resumo,
    )
    return resumo
