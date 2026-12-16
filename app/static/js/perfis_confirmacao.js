/* Confirma cada plataforma salva no monitoramento (passo a passo e Minha conta).
   O envio do formulario abre um modal com os dados publicos do perfil e
   pergunta "Essa e a sua conta?". Salvar nao recarrega a pagina: o resultado
   volta em JSON e a lista e atualizada no lugar. Sem JS o formulario continua
   funcionando como antes. */
(function () {
  "use strict";

  var modal = null;
  var pendente = null;
  var candidatoEscolhido = null;
  var linhaAtual = null;

  function el(seletor) {
    return modal ? modal.querySelector(seletor) : null;
  }

  function texto(seletor, valor) {
    var alvo = el(seletor);
    if (!alvo) return;
    alvo.textContent = valor || "";
    alvo.hidden = !valor;
  }

  function campos(linha) {
    return {
      plataforma: linha.querySelector("select[name='plataforma']"),
      arroba: linha.querySelector("input[name='arroba']"),
    };
  }

  function chave(linha) {
    var c = campos(linha);
    if (!c.plataforma || !c.arroba) return "";
    var arroba = (c.arroba.value || "").trim().replace(/^@+/, "").toLowerCase();
    if (!arroba) return "";
    return c.plataforma.value + ":" + arroba;
  }

  function linhasPreenchidas(form) {
    return Array.prototype.filter.call(
      form.querySelectorAll("[data-perfil-linha]"),
      function (linha) {
        var c = campos(linha);
        return c.arroba && (c.arroba.value || "").trim();
      }
    );
  }

  function status(linha, mensagem, tom) {
    var alvo = linha.querySelector("[data-perfil-status]");
    if (!alvo) return;
    alvo.textContent = mensagem || "";
    alvo.classList.toggle("ds-dica--sucesso", tom === "sucesso");
    alvo.classList.toggle("ds-dica--erro", tom === "erro");
  }

  function confirmada(linha) {
    return !!chave(linha) && linha.getAttribute("data-confirmado") === chave(linha);
  }

  function marcar(linha, confirmado, como) {
    if (confirmado) {
      var partes = chave(linha).split(":");
      linha.setAttribute("data-confirmado", chave(linha));
      status(linha, "Conta confirmada.", "sucesso");
      var oculto = linha.querySelector("input[data-confirmacao]");
      if (!oculto) {
        oculto = document.createElement("input");
        oculto.type = "hidden";
        oculto.name = "confirmacao";
        oculto.setAttribute("data-confirmacao", "1");
        linha.appendChild(oculto);
      }
      oculto.value = partes[0] + ":" + partes[1] + ":" + (como || "com_previa");
      var c = campos(linha);
      if (c.plataforma) c.plataforma.value = partes[0];
      if (c.arroba) c.arroba.value = partes[1];
    } else {
      linha.removeAttribute("data-confirmado");
      status(linha, "", "");
      var anterior = linha.querySelector("input[data-confirmacao]");
      if (anterior) anterior.remove();
    }
  }

  function renderCandidatos(lista) {
    var caixa = el("[data-confirmar-candidatos]");
    if (!caixa) return;
    caixa.innerHTML = "";
    if (!lista || !lista.length) {
      caixa.hidden = true;
      return;
    }
    caixa.hidden = false;
    var titulo = document.createElement("p");
    titulo.className = "ds-rotulo m-0";
    titulo.textContent = "Qual destas contas é a sua?";
    caixa.appendChild(titulo);
    lista.forEach(function (item, indice) {
      var rotulo = document.createElement("label");
      rotulo.className = "flex items-start gap-2 text-sm";
      var radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "candidato-perfil";
      radio.value = JSON.stringify(item);
      radio.checked = indice === 0;
      rotulo.appendChild(radio);
      var nome = document.createElement("span");
      nome.textContent = (item.nome || "@" + item.arroba) + " · @" + item.arroba;
      rotulo.appendChild(nome);
      caixa.appendChild(rotulo);
    });
  }

  function iniciais(nome, arroba) {
    var limpo = (nome || "").trim();
    if (limpo) {
      var partes = limpo.split(/\s+/).filter(Boolean);
      var letras = partes.slice(0, 2).map(function (parte) {
        return parte.charAt(0);
      });
      return letras.join("").toUpperCase();
    }
    return (arroba || "?").slice(0, 2).toUpperCase();
  }

  // A foto do perfil é servida pelo nosso site a partir do coletor: quando a
  // leitura falha naquele instante (site recusou, intervalo entre leituras),
  // uma nova tentativa costuma trazer a imagem. Uma só, sempre pelo nosso
  // endereço, sem pedir nada ao site de origem. Cada endereço tem direito a
  // uma tentativa; se ela também falhar, quem chamou decide o que mostrar.
  var tentativasDeFoto = new WeakMap();

  function fotoComTentativa(foto, aoFalhar) {
    if (!foto) return;
    foto.addEventListener("error", function () {
      var atual = foto.getAttribute("src") || "";
      var base = atual.split("?")[0];
      var tentadas = tentativasDeFoto.get(foto) || [];
      if (!base || tentadas.indexOf(base) !== -1) {
        if (aoFalhar) aoFalhar();
        return;
      }
      tentadas.push(base);
      tentativasDeFoto.set(foto, tentadas);
      setTimeout(function () {
        foto.src = base + "?nova=" + Date.now();
      }, 1000);
    });
  }

  function preencher(dados) {
    candidatoEscolhido = null;
    renderCandidatos(dados.candidatos);
    texto("[data-confirmar-plataforma]", dados.plataforma_nome);
    texto("[data-confirmar-nome]", dados.nome);
    texto("[data-confirmar-arroba]", "@" + dados.arroba);
    texto("[data-confirmar-bio]", dados.bio);
    texto("[data-confirmar-aviso]", dados.aviso);

    // Os dados publicos sao do proprio perfil; o nome do fornecedor da busca
    // nao diz nada a criadora e nao aparece aqui.
    var dadosPublicos = [];
    if (dados.consulta) dadosPublicos.push("Dados públicos do seu perfil");
    if (dados.seguidores) dadosPublicos.push(dados.seguidores + " seguidores");
    if (dados.seguindo) dadosPublicos.push(dados.seguindo + " seguindo");
    if (dados.verificado) dadosPublicos.push("Perfil verificado");
    texto("[data-confirmar-dados]", dadosPublicos.join(" · "));

    var link = el("[data-confirmar-link]");
    if (link) link.href = dados.link || "#";

    var foto = el("[data-confirmar-foto]");
    var bolinha = el("[data-confirmar-iniciais]");
    if (foto) {
      if (dados.foto) {
        foto.hidden = false;
        foto.src = dados.foto;
      } else {
        foto.hidden = true;
        foto.removeAttribute("src");
      }
    }
    // Sem foto, a bolinha com as iniciais: o modal nunca fica sem nada no
    // lugar da imagem (era o caso do Privacy).
    if (bolinha) {
      bolinha.textContent = iniciais(dados.nome, dados.arroba);
      bolinha.hidden = !!dados.foto;
    }

    var explicacao = el("[data-confirmar-explicacao]");
    if (explicacao) {
      explicacao.textContent =
        dados.estado === "encontrado" || dados.estado === "varios_candidatos"
          ? "Confira a foto, o @ e o link antes de salvar."
          : "Não conseguimos abrir o perfil agora. Confira o @ ou cole o link do seu perfil.";
    }

    // Sem nada encontrado não dá para dizer "sim, é minha": o botão some e
    // fica só a opção honesta de salvar sem conferir o perfil.
    var achado = dados.estado === "encontrado" || dados.estado === "varios_candidatos";
    var sim = el("[data-confirmar-sim]");
    if (sim) {
      sim.hidden = !achado;
      sim.disabled = !achado;
    }
    var sem = el("[data-confirmar-salvar-sem]");
    if (sem) {
      sem.hidden = achado;
      sem.disabled = achado;
    }
  }

  function responder(resposta) {
    var resolver = pendente;
    pendente = null;
    if (window.dsUI && window.dsUI.fecharModal) window.dsUI.fecharModal(modal);
    else if (modal) modal.hidden = true;
    if (resolver) resolver(resposta);
  }

  function abrir(dados, gatilho) {
    preencher(dados);
    if (window.dsUI && window.dsUI.abrirModal) window.dsUI.abrirModal(modal, gatilho);
    else modal.hidden = false;
    return new Promise(function (resolve) {
      pendente = resolve;
    });
  }

  function consultar(linha) {
    var c = campos(linha);
    var form = linha.closest("form");
    var token = form && form.querySelector("input[name='csrf_token']");
    var corpo = new FormData();
    var digitado = (c.arroba.value || "").trim();
    // Link colado: o servidor descobre a plataforma e o @.
    if (digitado.indexOf("://") !== -1 || digitado.indexOf("/") !== -1) {
      corpo.append("url", digitado);
    } else {
      corpo.append("plataforma", c.plataforma.value);
      corpo.append("arroba", digitado);
    }
    corpo.append("csrf_token", token ? token.value : "");
    status(linha, "Procurando o perfil…", "");

    return fetch("/onboarding/perfis/verificar", {
      method: "POST",
      body: corpo,
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (resposta) {
        return resposta
          .json()
          .catch(function () {
            return {};
          })
          .then(function (json) {
            return { ok: resposta.ok && json && json.ok, json: json || {} };
          });
      })
      .catch(function () {
        return {
          ok: false,
          json: { erro: "Não foi possível procurar agora. Tente de novo." },
        };
      });
  }

  function confirmarLinha(linha, gatilho) {
    return consultar(linha).then(function (resultado) {
      if (!resultado.ok) {
        status(linha, resultado.json.erro || "Não foi possível procurar o perfil.", "erro");
        var c = campos(linha);
        if (c.arroba) c.arroba.focus();
        return false;
      }
      status(linha, "", "");
      var perfil = resultado.json.perfil || {};
      var c = campos(linha);
      if (perfil.arroba && c.arroba) c.arroba.value = perfil.arroba;
      if (perfil.plataforma && c.plataforma) c.plataforma.value = perfil.plataforma;
      linhaAtual = linha;
      return abrir(perfil, gatilho).then(function (confirmado) {
        if (confirmado) {
          if (candidatoEscolhido) {
            c.arroba.value = candidatoEscolhido.arroba;
          }
          marcar(linha, true, perfil.consulta ? "com_previa" : "sem_previa");
        } else {
          marcar(linha, false);
          var alvo = campos(linha).arroba;
          if (alvo) alvo.focus();
        }
        return !!confirmado;
      });
    });
  }

  function mensagem(form, texto, tom) {
    var alvo = form.querySelector("[data-perfis-retorno]");
    if (!alvo) return;
    alvo.textContent = texto || "";
    alvo.hidden = !texto;
    alvo.className =
      "ds-alerta " + (tom === "erro" ? "ds-alerta--erro" : "ds-alerta--sucesso");
  }

  function listaAtualizada(perfis, form) {
    var lista = document.querySelector("[data-perfis-lista]");
    var modelo = document.getElementById("modelo-perfil-salvo");
    if (!lista || !modelo || !perfis) return;
    lista.innerHTML = "";
    var voltar = form.querySelector("input[name='voltar_para']");
    perfis.forEach(function (perfil) {
      var item = modelo.content.firstElementChild.cloneNode(true);
      var arroba = item.querySelector("[data-perfil-arroba]");
      var plataforma = item.querySelector("[data-perfil-plataforma]");
      var remover = item.querySelector("[data-perfil-remover]");
      var pausar = item.querySelector("[data-perfil-pausar]");
      var foto = item.querySelector("[data-perfil-foto]");
      var iniciaisEl = item.querySelector("[data-perfil-iniciais]");
      if (foto && iniciaisEl) {
        if (perfil.foto) {
          foto.src = perfil.foto;
          foto.hidden = false;
          iniciaisEl.hidden = true;
        } else {
          foto.hidden = true;
          foto.removeAttribute("src");
          iniciaisEl.textContent = iniciais("", perfil.arroba);
          iniciaisEl.hidden = false;
        }
      }
      if (arroba) arroba.textContent = "@" + perfil.arroba;
      if (plataforma) {
        plataforma.textContent =
          perfil.plataforma_nome +
          " · " +
          (perfil.status === "ativo" ? "ativo" : "pausado");
      }
      if (remover) {
        remover.action = "/onboarding/perfis/" + perfil.id + "/excluir";
        var oculto = remover.querySelector("input[name='voltar_para']");
        if (oculto && voltar) oculto.value = voltar.value;
      }
      if (pausar) {
        pausar.action = "/onboarding/perfis/" + perfil.id + "/status";
        var ocultoPausar = pausar.querySelector("input[name='voltar_para']");
        if (ocultoPausar && voltar) ocultoPausar.value = voltar.value;
        var rotulo = pausar.querySelector("[data-perfil-pausar-texto]");
        if (rotulo) rotulo.textContent = perfil.status === "ativo" ? "Pausar" : "Reativar";
      }
      lista.appendChild(item);
    });
    lista.hidden = !perfis.length;
    var vazio = document.querySelector("[data-perfis-vazio]");
    if (vazio) vazio.hidden = !!perfis.length;
  }

  function limparFormulario(form) {
    Array.prototype.forEach.call(
      form.querySelectorAll("[data-perfil-linha]"),
      function (linha) {
        var c = campos(linha);
        if (c.arroba) c.arroba.value = "";
        esquecer(linha);
        status(linha, "", "");
      }
    );
    var nome = form.querySelector("input[name='nome_publico']");
    if (nome) nome.value = "";
    var pagina = form.querySelector("input[name='pagina_url']");
    if (pagina) pagina.value = "";
  }

  function enviar(form) {
    return fetch(form.getAttribute("action") || window.location.pathname, {
      method: "POST",
      body: new FormData(form),
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (resposta) {
        return resposta
          .json()
          .catch(function () {
            return {};
          })
          .then(function (json) {
            return { ok: resposta.ok && json && (json.ok !== false), json: json || {} };
          });
      })
      .catch(function () {
        return {
          ok: false,
          json: { erro: "Não foi possível salvar agora. Tente de novo." },
        };
      });
  }

  function salvar(form, botao) {
    return enviar(form).then(function (resultado) {
      if (botao) botao.disabled = false;
      if (!resultado.ok) {
        mensagem(form, resultado.json.erro || "Não foi possível salvar agora.", "erro");
        return false;
      }
      mensagem(form, resultado.json.mensagem || "Perfil salvo.", "sucesso");
      listaAtualizada(resultado.json.perfis, form);
      limparFormulario(form);
      Array.prototype.forEach.call(
        document.querySelectorAll("[data-continuar-perfil]"),
        function (link) {
          link.hidden = false;
        }
      );
      if (resultado.json.proximo) {
        window.location.assign(resultado.json.proximo);
      }
      return true;
    });
  }

  document.addEventListener("submit", function (evento) {
    var form = evento.target.closest("[data-perfis-form]");
    if (!form || form.getAttribute("data-envio-confirmado") === "1") return;
    var linhas = linhasPreenchidas(form);
    var temNome = form.querySelector("input[name='nome_publico']");
    var temPagina = form.querySelector("input[name='pagina_url']");
    if (!linhas.length && !(temNome && temNome.value.trim()) && !(temPagina && temPagina.value.trim())) {
      return;
    }

    evento.preventDefault();
    var botao = form.querySelector("button[type='submit']");
    if (botao) botao.disabled = true;

    var cadeia = Promise.resolve(true);
    linhas.forEach(function (linha) {
      cadeia = cadeia.then(function (ok) {
        if (!ok || confirmada(linha)) return ok;
        return confirmarLinha(linha, botao);
      });
    });

    // O envio programatico nao leva o botao clicado; "avancar" decide se a
    // tela segue para o passo seguinte ou fica para cadastrar mais contas.
    var clicado = evento.submitter;
    if (clicado && clicado.name === "avancar") {
      var oculto = form.querySelector("input[type=hidden][name='avancar']");
      if (!oculto) {
        oculto = document.createElement("input");
        oculto.type = "hidden";
        oculto.name = "avancar";
        form.appendChild(oculto);
      }
      oculto.value = clicado.value;
    }

    cadeia.then(function (ok) {
      if (!ok) {
        if (botao) botao.disabled = false;
        return;
      }
      salvar(form, botao);
    });
  });

  document.addEventListener("click", function (evento) {
    if (modal) {
      if (evento.target.closest("[data-confirmar-sim]")) {
        evento.preventDefault();
        var marcado = modal.querySelector("input[name='candidato-perfil']:checked");
        candidatoEscolhido = null;
        if (marcado) {
          try {
            candidatoEscolhido = JSON.parse(marcado.value);
          } catch (erro) {
            candidatoEscolhido = null;
          }
        }
        responder(true);
        return;
      }
      if (evento.target.closest("[data-confirmar-salvar-sem]")) {
        evento.preventDefault();
        candidatoEscolhido = null;
        responder(true);
        return;
      }
      if (evento.target.closest("[data-confirmar-nao-encontrei]")) {
        evento.preventDefault();
        var linha = linhaAtual;
        responder(false);
        if (linha) {
          status(
            linha,
            "Confira o @ ou cole o link do perfil para acertar o endereço.",
            "erro"
          );
          var campo = campos(linha).arroba;
          if (campo) campo.focus();
        }
        return;
      }
      if (evento.target.closest("[data-confirmar-nao]")) {
        evento.preventDefault();
        responder(false);
        return;
      }
    }

    var buscar = evento.target.closest("[data-buscar-perfis]");
    if (buscar) {
      evento.preventDefault();
      buscarContas(buscar);
      return;
    }

    var simDescoberta = evento.target.closest("[data-descoberta-sim]");
    if (simDescoberta) {
      evento.preventDefault();
      responderDescoberta(simDescoberta, "confirmar");
      return;
    }
    var naoDescoberta = evento.target.closest("[data-descoberta-nao]");
    if (naoDescoberta) {
      evento.preventDefault();
      responderDescoberta(naoDescoberta, "rejeitar");
      return;
    }
    var depoisDescoberta = evento.target.closest("[data-descoberta-depois]");
    if (depoisDescoberta) {
      evento.preventDefault();
      responderDescoberta(depoisDescoberta, "depois");
      return;
    }

    var usar = evento.target.closest("[data-usar-descoberto]");
    if (usar) {
      evento.preventDefault();
      usarDescoberto(usar);
    }
  });

  function buscarContas(botao) {
    var form = botao.closest("[data-perfis-form]");
    if (!form) return;
    var linha = form.querySelector("[data-perfil-linha]");
    var c = linha ? campos(linha) : null;
    var token = form.querySelector("input[name='csrf_token']");
    var caixa = form.querySelector("[data-busca-resultados]");
    var aviso = form.querySelector("[data-perfil-status]");
    if (!c || !caixa) return;
    var entrada = (c.arroba.value || "").trim();
    if (!entrada) {
      if (aviso) aviso.textContent = "Informe o seu @ ou o link do perfil.";
      if (c.arroba) c.arroba.focus();
      return;
    }
    var alvoBusca =
      entrada.indexOf("://") === -1 && entrada.indexOf("/") === -1
        ? "@" + entrada.replace(/^@+/, "")
        : "seu perfil";
    var corpo = new FormData();
    corpo.append("entrada", entrada);
    corpo.append("csrf_token", token ? token.value : "");
    caixa.innerHTML = "";
    caixa.hidden = true;
    if (aviso) aviso.textContent = "Procurando " + alvoBusca + " nas suas redes…";
    botao.disabled = true;
    botao.textContent = "Buscando…";
    mostrarBusca(caixa, alvoBusca);

    fetch("/onboarding/perfis/buscar", {
      method: "POST",
      body: corpo,
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (resposta) {
        return resposta.json().catch(function () {
          return {};
        });
      })
      .then(function (dados) {
        botao.disabled = false;
        botao.textContent = "Buscar minhas contas";
        if (!dados || !dados.ok) {
          caixa.innerHTML = "";
          caixa.hidden = true;
          if (aviso) aviso.textContent = (dados && dados.erro) || "Não foi possível buscar agora.";
          return;
        }
        renderContas(dados, caixa, aviso);
      })
      .catch(function () {
        botao.disabled = false;
        botao.textContent = "Buscar minhas contas";
        caixa.innerHTML = "";
        caixa.hidden = true;
        if (aviso) aviso.textContent = "Não foi possível buscar agora. Tente de novo.";
      });
  }

  function mostrarBusca(caixa, alvo) {
    caixa.innerHTML = "";
    var bloco = document.createElement("div");
    bloco.className = "rounded-xl border border-borda bg-fundo px-3 py-2.5";
    bloco.setAttribute("role", "status");
    var titulo = document.createElement("p");
    titulo.className = "ds-lista__titulo";
    titulo.textContent = "Procurando " + alvo + " nas suas redes…";
    bloco.appendChild(titulo);
    var barra = document.createElement("progress");
    barra.className = "usage-progress";
    barra.setAttribute("aria-label", "Buscando contas");
    bloco.appendChild(barra);
    var dica = document.createElement("p");
    dica.className = "ds-dica m-0";
    dica.textContent =
      "Estamos olhando as páginas públicas do seu @ nas redes e sites cadastrados. Pode levar até 1 minuto. Nada é salvo até você confirmar.";
    bloco.appendChild(dica);
    caixa.appendChild(bloco);
    caixa.hidden = false;
  }

  function cartaoDescoberta(item, caixa) {
    var bloco = document.createElement("div");
    bloco.className =
      "flex flex-wrap items-center gap-2 rounded-xl border border-borda bg-fundo px-3 py-2";
    bloco.setAttribute("data-descoberta-cartao", String(item.id || ""));
    var foto = document.createElement("img");
    foto.className = "ds-conta-encontrada__foto";
    foto.alt = "";
    if (item.foto) foto.src = item.foto;
    else foto.hidden = true;
    bloco.appendChild(foto);
    var bolinha = document.createElement("span");
    bolinha.className = "ds-conta-encontrada__iniciais";
    bolinha.setAttribute("aria-hidden", "true");
    bolinha.textContent = iniciais(item.nome, item.arroba);
    bolinha.hidden = !!item.foto;
    bloco.appendChild(bolinha);
    fotoComTentativa(foto, function () {
      foto.hidden = true;
      foto.removeAttribute("src");
      bolinha.hidden = false;
    });

    var info = document.createElement("div");
    info.className = "min-w-0 flex-1";
    var titulo = document.createElement("p");
    titulo.className = "ds-lista__titulo";
    titulo.textContent = item.nome || "@" + item.arroba;
    info.appendChild(titulo);
    var detalhe = document.createElement("p");
    detalhe.className = "ds-lista__texto";
    detalhe.textContent =
      "@" + item.arroba + " · " + (item.plataforma_nome || item.plataforma);
    info.appendChild(detalhe);
    bloco.appendChild(info);

    var link = item.link || "";
    if (link) {
      var ver = document.createElement("a");
      ver.className = "ds-btn ds-btn--fantasma ds-btn--pequeno";
      ver.href = link;
      ver.target = "_blank";
      ver.rel = "noopener";
      ver.textContent = "Ver conta";
      bloco.appendChild(ver);
    }

    if (item.ja_salvo) {
      var salva = document.createElement("span");
      salva.className = "ds-dica";
      salva.textContent = "Já salva";
      bloco.appendChild(salva);
    } else {
      var acoes = document.createElement("div");
      acoes.className = "flex flex-wrap items-center gap-2";
      var sim = document.createElement("button");
      sim.type = "button";
      sim.className = "ds-btn ds-btn--primario ds-btn--pequeno";
      sim.textContent = "Sim, é minha";
      sim.setAttribute("data-descoberta-sim", "1");
      sim.setAttribute("data-descoberta-id", String(item.id || ""));
      acoes.appendChild(sim);
      var nao = document.createElement("button");
      nao.type = "button";
      nao.className = "ds-btn ds-btn--secundario ds-btn--pequeno";
      nao.textContent = "Não é minha";
      nao.setAttribute("data-descoberta-nao", "1");
      nao.setAttribute("data-descoberta-id", String(item.id || ""));
      acoes.appendChild(nao);
      var depois = document.createElement("button");
      depois.type = "button";
      depois.className = "ds-btn ds-btn--fantasma ds-btn--pequeno";
      depois.textContent = "Agora não";
      depois.setAttribute("data-descoberta-depois", "1");
      acoes.appendChild(depois);
      bloco.appendChild(acoes);
    }
    caixa.appendChild(bloco);
  }

  function renderContas(dados, caixa, aviso) {
    caixa.innerHTML = "";
    var encontrados = dados.encontrados || [];
    var sugestoes = dados.sugestoes || [];
    var total = encontrados.length + sugestoes.length;
    if (!total) {
      var vazio = document.createElement("p");
      vazio.className = "ds-dica m-0";
      vazio.textContent =
        dados.aviso ||
        "Não encontramos esse @ agora. Confira o @ ou cole o link do perfil.";
      caixa.appendChild(vazio);
      caixa.hidden = false;
      if (aviso) aviso.textContent = "Nenhuma conta encontrada.";
      return;
    }
    if (aviso) {
      aviso.textContent = dados.aviso || "";
    }
    var titulo = document.createElement("p");
    titulo.className = "ds-card__titulo m-0";
    titulo.textContent = dados.arroba
      ? "Achamos estas contas com o @" + dados.arroba + ". Quais são suas?"
      : "Achamos estas contas. Quais são suas?";
    caixa.appendChild(titulo);
    var dica = document.createElement("p");
    dica.className = "ds-dica m-0";
    dica.textContent =
      "Confira nome, foto e @. Nada é salvo até você clicar em “Sim, é minha”.";
    caixa.appendChild(dica);
    if (encontrados.length) {
      encontrados.forEach(function (item) {
        cartaoDescoberta(item, caixa);
      });
    }
    if (sugestoes.length) {
      var subtitulo = document.createElement("p");
      subtitulo.className = "ds-rotulo m-0 mt-2";
      subtitulo.textContent = "Também aparecem nos links da sua bio";
      caixa.appendChild(subtitulo);
      sugestoes.forEach(function (item) {
        cartaoDescoberta(item, caixa);
      });
    }
    caixa.hidden = false;
  }

  function responderDescoberta(botao, acao) {
    var cartao = botao.closest("[data-descoberta-cartao]");
    var form = botao.closest("[data-perfis-form]");
    if (!cartao || !form) return;
    if (acao === "depois") {
      cartao.remove();
      var caixa = form.querySelector("[data-busca-resultados]");
      if (caixa && !caixa.querySelector("[data-descoberta-cartao]")) {
        caixa.hidden = true;
      }
      return;
    }
    var id = botao.getAttribute("data-descoberta-id") || cartao.getAttribute("data-descoberta-cartao");
    if (!id) return;
    var token = form.querySelector("input[name='csrf_token']");
    var corpo = new FormData();
    corpo.append("csrf_token", token ? token.value : "");
    Array.prototype.forEach.call(cartao.querySelectorAll("button"), function (b) {
      b.disabled = true;
    });
    fetch("/onboarding/descoberta/" + encodeURIComponent(id) + "/" + (acao === "confirmar" ? "confirmar" : "rejeitar"), {
      method: "POST",
      body: corpo,
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    })
      .then(function (resposta) {
        return resposta
          .json()
          .catch(function () {
            return {};
          })
          .then(function (json) {
            return { ok: resposta.ok && json && json.ok, json: json || {} };
          });
      })
      .then(function (resultado) {
        if (!resultado.ok) {
          Array.prototype.forEach.call(cartao.querySelectorAll("button"), function (b) {
            b.disabled = false;
          });
          mensagem(form, resultado.json.erro || "Não foi possível salvar agora.", "erro");
          return;
        }
        if (acao === "confirmar") {
          listaAtualizada(resultado.json.perfis, form);
          mensagem(form, resultado.json.mensagem || "Conta confirmada.", "sucesso");
          Array.prototype.forEach.call(
            document.querySelectorAll("[data-continuar-perfil]"),
            function (link) {
              link.hidden = false;
            }
          );
        } else {
          mensagem(form, "Conta descartada.", "sucesso");
        }
        cartao.remove();
        var caixa = form.querySelector("[data-busca-resultados]");
        if (caixa && !caixa.querySelector("[data-descoberta-cartao]")) {
          caixa.hidden = true;
        }
      })
      .catch(function () {
        Array.prototype.forEach.call(cartao.querySelectorAll("button"), function (b) {
          b.disabled = false;
        });
        mensagem(form, "Não foi possível salvar agora. Tente de novo.", "erro");
      });
  }

  function usarDescoberto(botao) {
    var form = botao.closest("[data-perfis-form]");
    if (!form) return;
    var linha = form.querySelector("[data-perfil-linha]");
    if (!linha) return;
    var c = campos(linha);
    var plataforma = botao.getAttribute("data-plataforma") || "";
    var arroba = botao.getAttribute("data-arroba") || "";
    if (c.plataforma) c.plataforma.value = plataforma;
    if (c.arroba) c.arroba.value = arroba;
    marcar(linha, false);
    linhaAtual = linha;

    // A conta veio da busca: o modal so mostra a foto, o @ e o link para ela
    // confirmar. A lista de encontradas continua na tela, e confirmar aqui ja
    // basta para salvar — o envio nao repete a consulta do perfil.
    abrir(
      {
        plataforma: plataforma,
        plataforma_nome: botao.getAttribute("data-plataforma-nome") || "",
        arroba: arroba,
        nome: botao.getAttribute("data-nome") || "",
        link: botao.getAttribute("data-link") || "",
        foto: botao.getAttribute("data-foto") || "",
        estado: "encontrado",
        consulta: true,
      },
      botao
    ).then(function (confirmado) {
      if (!confirmado) return;
      marcar(linha, true, "com_previa");
      botao.disabled = true;
      botao.textContent = "Salvando…";
      // Confirmou o modal: a conta já é salva, sem precisar de outro clique.
      // A lista continua na tela para ela confirmar as outras plataformas.
      salvar(form, botao).then(function (ok) {
        var aviso = form.querySelector("[data-perfil-status]");
        if (!ok) {
          botao.disabled = false;
          botao.textContent = "Essa é a minha conta";
          return;
        }
        botao.textContent = "Salva";
        botao.disabled = true;
        if (aviso) {
          aviso.textContent =
            "Conta salva. Confirme outra da lista ou busque um @ diferente.";
        }
      });
    });
  }

  function esquecer(linha) {
    linha.removeAttribute("data-confirmado");
    var oculto = linha.querySelector("input[data-confirmacao]");
    if (oculto) oculto.remove();
    status(linha, "", "");
  }

  document.addEventListener("input", function (evento) {
    var linha = evento.target.closest("[data-perfil-linha]");
    if (linha && evento.target.name === "arroba" && !confirmada(linha)) {
      esquecer(linha);
    }
  });

  // Enter no campo do @ busca as contas, em vez de salvar só o que foi digitado.
  document.addEventListener("keydown", function (evento) {
    if (evento.key !== "Enter" || evento.target.name !== "arroba") return;
    var form = evento.target.closest("[data-perfis-form]");
    var buscar = form && form.querySelector("[data-buscar-perfis]");
    if (!buscar) return;
    evento.preventDefault();
    buscarContas(buscar);
  });

  document.addEventListener("change", function (evento) {
    var linha = evento.target.closest("[data-perfil-linha]");
    if (linha && evento.target.name === "plataforma") esquecer(linha);
  });

  // O passo 1 já chega com o nick do cadastro: a busca começa sozinha. O
  // servidor só manda o atributo uma vez, então recarregar não gasta Fetch.
  document.addEventListener("DOMContentLoaded", function () {
    var formAuto = document.querySelector(
      "[data-perfis-form][data-busca-automatica]"
    );
    if (!formAuto) return;
    var botaoAuto = formAuto.querySelector("[data-buscar-perfis]");
    var campoAuto = formAuto.querySelector("input[name='arroba']");
    if (!botaoAuto || !campoAuto || !(campoAuto.value || "").trim()) return;
    if (formAuto.getAttribute("data-busca-auto-iniciada") === "1") return;
    formAuto.setAttribute("data-busca-auto-iniciada", "1");
    buscarContas(botaoAuto);
  });

  document.addEventListener("DOMContentLoaded", function () {
    modal = document.getElementById("modal-confirmar-perfil");
    if (!modal) return;
    // Avatar que o site não conseguiu servir some, em vez de virar imagem
    // quebrada: a foto é pública e vem sempre do coletor, nunca do site de
    // origem. Nesse caso a bolinha com as iniciais assume o lugar.
    var foto = el("[data-confirmar-foto]");
    if (foto) {
      fotoComTentativa(foto, function () {
        foto.hidden = true;
        foto.removeAttribute("src");
        var bolinha = el("[data-confirmar-iniciais]");
        if (bolinha) bolinha.hidden = false;
      });
    }
    // Fechar pelo Esc ou pelo fundo tambem conta como "não".
    modal.addEventListener("ds:modal-fechado", function () {
      if (!pendente) return;
      var resolver = pendente;
      pendente = null;
      resolver(false);
    });
  });
})();
