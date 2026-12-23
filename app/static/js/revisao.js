/* Fila de revisão: salva a decisão sem recarregar e oferece "Desfazer" por alguns segundos. */
(function () {
  "use strict";

  var barra = document.getElementById("revisao-desfazer");
  var texto = document.getElementById("revisao-desfazer-texto");
  var anteriores = document.getElementById("revisao-anteriores");
  var leaks = document.getElementById("revisao-leaks");
  var paginas = document.getElementById("revisao-paginas");
  var rejeicoes = document.getElementById("revisao-rejeicoes");
  var faixas = document.getElementById("revisao-faixas");
  var imagemUndo = document.getElementById("revisao-imagem-undo");
  var fechar = document.getElementById("revisao-desfazer-fechar");
  var ignorar = document.getElementById("revisao-ignorar");
  var ignorarTexto = document.getElementById("revisao-ignorar-texto");
  var ignorarDominio = document.getElementById("revisao-ignorar-dominio");
  var ignorarNao = document.getElementById("revisao-ignorar-nao");
  var temporizador = null;

  function esconderDesfazer() {
    if (!barra) return;
    barra.hidden = true;
    if (temporizador) {
      clearTimeout(temporizador);
      temporizador = null;
    }
  }

  function mostrarDesfazer(dados) {
    if (!barra || !anteriores || !leaks) return;
    anteriores.value = JSON.stringify(dados.anteriores || {});
    leaks.value = JSON.stringify(dados.leaks_criados || []);
    if (paginas) paginas.value = JSON.stringify(dados.paginas_criadas || []);
    // Decisão comum não leva rejeições por hash nem faixas arquivadas; limpa o
    // que o card com imagem tiver deixado no painel.
    if (rejeicoes) rejeicoes.value = JSON.stringify(dados.rejeicoes || []);
    if (faixas) faixas.value = JSON.stringify(dados.faixas_anteriores || {});
    if (imagemUndo) imagemUndo.value = "";
    if (texto) texto.textContent = dados.mensagem || "Revisão salva. Dá para desfazer por alguns segundos.";
    barra.hidden = false;
    barra.scrollIntoView({ block: "nearest", behavior: "smooth" });
    if (temporizador) clearTimeout(temporizador);
    temporizador = setTimeout(esconderDesfazer, 8000);
  }

  function mostrarIgnorar(sugestao) {
    if (!ignorar || !sugestao) return;
    if (ignorarTexto) {
      ignorarTexto.textContent =
        'Você marcou ' + sugestao.total + ' itens de ' + sugestao.dominio +
        ' como "Não é". Ignorar esse domínio nas próximas buscas?';
    }
    if (ignorarDominio) ignorarDominio.value = sugestao.dominio;
    ignorar.hidden = false;
  }

  if (fechar) fechar.addEventListener("click", esconderDesfazer);
  if (ignorarNao) {
    ignorarNao.addEventListener("click", function () {
      if (ignorar) ignorar.hidden = true;
    });
  }

  // A coleta da foto também pode mudar a faixa do card (imagem parecida ou
  // não). Com a ordem sugerida ativa, o card atualiza o selo e sobe para o
  // lugar certo sem recarregar a fila.
  function reposicionarPorFaixa(card, resultado) {
    if (!card || typeof resultado.prioridade_faixa !== "number") return;
    var selo = card.querySelector("[data-faixa-selo]");
    if (!selo) return;
    var faixa = resultado.prioridade_faixa;
    card.dataset.faixa = String(faixa);
    if (resultado.prioridade_rotulo) selo.textContent = resultado.prioridade_rotulo;
    var cards = Array.prototype.slice.call(
      document.querySelectorAll("[data-card-revisao]")
    );
    for (var i = 0; i < cards.length; i++) {
      if (cards[i] !== card && Number(cards[i].dataset.faixa) > faixa) {
        cards[i].parentElement.insertBefore(card, cards[i]);
        return;
      }
    }
    var ultimo = cards[cards.length - 1];
    if (ultimo && ultimo !== card) {
      ultimo.parentElement.insertBefore(card, ultimo.nextSibling);
    }
  }

  // A foto do resultado aparece sozinha: o card sem prévia pede a coleta
  // assim que a fila abre e troca o aviso pela imagem. Se o site não publicar
  // imagem, o aviso explica e o botão de tentar de novo aparece.
  function carregarPrevia(bloco) {
    var img = bloco.querySelector("[data-previa-img]");
    var form = bloco.querySelector("[data-previa-form]");
    var figura = bloco.querySelector("[data-previa-figura]");
    var estado = bloco.querySelector("[data-previa-estado]");
    if (!img || !form || img.getAttribute("src")) return;
    fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { Accept: "application/json" },
    })
      .then(function (resposta) { return resposta.json(); })
      .then(function (resultado) {
        if (resultado && resultado.ok && resultado.imagem_url) {
          img.src = resultado.imagem_url + "?t=" + Date.now();
          if (figura) figura.style.display = "";
          if (estado) estado.style.display = "none";
          reposicionarPorFaixa(bloco.closest("[data-card-revisao]"), resultado);
          return;
        }
        if (estado) {
          estado.textContent = (resultado && resultado.mensagem) ||
            "Não foi possível trazer a foto deste site.";
        }
        form.style.display = "";
      })
      .catch(function () {
        if (estado) estado.textContent = "Não foi possível trazer a foto deste site.";
        form.style.display = "";
      });
  }

  document.querySelectorAll("[data-previa]").forEach(carregarPrevia);

  // Decisão em lote: o checkbox de cada card fica fora do formulário (cards
  // têm formulários próprios) e usa o atributo form="revisao-lote".
  var lote = document.getElementById("revisao-lote");
  if (lote) {
    var contagem = document.getElementById("revisao-lote-contagem");
    var botoesLote = lote.querySelectorAll("button[data-lote]");
    var caixas = document.querySelectorAll("[data-lote-check]");
    // Sem nenhum card selecionavel (por exemplo, cards com imagem em duvida),
    // o painel nao teria o que fazer; esconde para nao parecer perdido.
    if (!caixas.length) lote.style.display = "none";
    var atualizarLote = function () {
      var total = document.querySelectorAll("[data-lote-check]:checked").length;
      if (contagem) {
        contagem.textContent = total
          ? total + " card(s) selecionado(s)"
          : "Nenhum selecionado";
      }
      botoesLote.forEach(function (botao) { botao.disabled = !total; });
    };
    caixas.forEach(function (caixa) {
      caixa.addEventListener("change", atualizarLote);
    });
    atualizarLote();
  }

  // Remove só os cards que foram marcados como oficiais/página da criadora;
  // os outros resultados da fila continuam na tela.
  function removerCardsDosIds(ids) {
    var marcados = {};
    (ids || []).forEach(function (id) { marcados[String(id)] = true; });
    if (!Object.keys(marcados).length) return;
    document.querySelectorAll("[data-card-revisao]").forEach(function (card) {
      var lista = (card.dataset.candidatoIds || "").split(",");
      var contem = lista.some(function (id) {
        return marcados[String(id).trim()];
      });
      if (contem) card.remove();
    });
  }

  function ligarBotaoEnviado(form) {
    form.querySelectorAll("button[name]").forEach(function (botao) {
      botao.addEventListener("click", function () {
        form.dataset.enviadoNome = botao.name;
        form.dataset.enviadoValor = botao.value;
      });
    });
  }

  function corpoComBotao(form, evento) {
    var corpo = new FormData(form);
    var enviado = evento.submitter || null;
    if (enviado && enviado.name) {
      corpo.append(enviado.name, enviado.value);
    } else if (form.dataset.enviadoNome) {
      corpo.append(form.dataset.enviadoNome, form.dataset.enviadoValor || "");
    }
    return corpo;
  }

  document.querySelectorAll("form[data-pagina-minha]").forEach(function (form) {
    form.addEventListener("submit", async function (evento) {
      evento.preventDefault();
      var card = form.closest("[data-card-revisao]");
      var erro = (card && card.querySelector("[data-erro]")) || form.querySelector("[data-erro]");
      var botoes = form.querySelectorAll("button");
      var textos = {};
      botoes.forEach(function (botao) {
        botao.disabled = true;
        botao.setAttribute("aria-busy", "true");
        textos[botao.id] = botao.textContent;
        botao.textContent = "Salvando...";
      });
      if (erro) erro.textContent = "";
      try {
        var resposta = await fetch(form.action, {
          method: "POST",
          body: new FormData(form),
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        var dados = await resposta.json().catch(function () { return {}; });
        if (!resposta.ok || !dados.ok) {
          throw new Error(dados.erro || "Não foi possível cadastrar esta página.");
        }
        removerCardsDosIds(dados.ids || []);
        if (dados.anteriores || dados.paginas_criadas) mostrarDesfazer(dados);
        if (!card) {
          form.querySelectorAll("input[name='url']").forEach(function (campo) {
            campo.value = "";
          });
        }
        if (erro) erro.textContent = dados.mensagem || "Pronto!";
      } catch (falha) {
        if (erro) erro.textContent = falha.message || "Não foi possível salvar agora.";
      } finally {
        botoes.forEach(function (botao) {
          botao.disabled = false;
          botao.removeAttribute("aria-busy");
          botao.textContent = textos[botao.id];
        });
      }
    });
  });

  document.querySelectorAll("form[data-perfil-falso]").forEach(function (form) {
    ligarBotaoEnviado(form);
    form.addEventListener("submit", async function (evento) {
      evento.preventDefault();
      var card = form.closest("[data-card-revisao]");
      var erro = card ? card.querySelector("[data-erro]") : null;
      var botoes = form.querySelectorAll("button");
      botoes.forEach(function (botao) {
        botao.disabled = true;
        botao.setAttribute("aria-busy", "true");
      });
      if (erro) erro.textContent = "";
      try {
        var resposta = await fetch(form.action, {
          method: "POST",
          body: corpoComBotao(form, evento),
          headers: { Accept: "application/json" },
          credentials: "same-origin",
        });
        var dados = await resposta.json().catch(function () { return {}; });
        if (!resposta.ok || !dados.ok) {
          throw new Error(dados.erro || "Não foi possível salvar agora.");
        }
        removerCardsDosIds(dados.ids || []);
        if (dados.anteriores || dados.paginas_criadas) mostrarDesfazer(dados);
      } catch (falha) {
        if (erro) erro.textContent = falha.message || "Não foi possível salvar agora.";
        botoes.forEach(function (botao) { botao.disabled = false; });
      } finally {
        botoes.forEach(function (botao) { botao.removeAttribute("aria-busy"); });
      }
    });
  });

  document.querySelectorAll("form[data-revisao]").forEach(function (form) {
    // FormData nao inclui o botao que submeteu; guardamos o valor do "status".
    form.querySelectorAll("button[name]").forEach(function (botao) {
      botao.addEventListener("click", function () {
        form.dataset.statusEscolhido = botao.value;
      });
    });

    form.addEventListener("submit", async function (evento) {
      evento.preventDefault();
      var card = form.closest("[data-card-revisao]");
      var erro = card ? card.querySelector("[data-erro]") : null;
      var botoes = form.querySelectorAll("button");
      var textoOriginal = {};
      
      botoes.forEach(function (botao) {
        botao.disabled = true;
        botao.setAttribute("aria-busy", "true");
        textoOriginal[botao.id] = botao.textContent;
        botao.textContent = "Salvando...";
      });
      if (erro) erro.textContent = "";
      var dados = new FormData(form);
      var enviado = evento.submitter || null;
      if (enviado && enviado.name) {
        dados.append(enviado.name, enviado.value);
      } else if (!dados.get("status") && form.dataset.statusEscolhido) {
        dados.append("status", form.dataset.statusEscolhido);
      }
      try {
        var resposta = await fetch(form.action, {
          method: "POST",
          body: dados,
          headers: { Accept: "application/json" },
        });
        var dados = await resposta.json();
        if (!resposta.ok || !dados.ok) {
          throw new Error(dados.erro || "Não foi possível salvar a revisão.");
        }
        botoes.forEach(function (botao) { botao.textContent = "Salvo ✓"; });
        setTimeout(function() {
          if (card) card.remove();
          mostrarDesfazer(dados);
          if (dados.sugerir_ignorar) mostrarIgnorar(dados.sugerir_ignorar);
          var restantes = document.querySelectorAll("[data-card-revisao]");
          if (!restantes.length) {
            window.location.href = "/revisao?mensagem=" +
              encodeURIComponent("Fila atualizada.");
          }
        }, 500);
      } catch (falha) {
        if (erro) erro.textContent = falha.message;
        botoes.forEach(function (botao) {
          botao.disabled = false;
          botao.removeAttribute("aria-busy");
          botao.textContent = textoOriginal[botao.id];
        });
      }
    });
  });

  // Atalhos de teclado: J/K andam entre os cartões e 1/2/3 escolhem uma das
  // três primeiras decisões do cartão em foco. Usa os mesmos botões do
  // formulário, então o salvamento e o desfazer continuam iguais.
  (function atalhosDeRevisao() {
    var cartaoAtual = null;

    function cartoes() {
      return Array.prototype.slice.call(document.querySelectorAll("[data-card-revisao]"));
    }

    function focar(cartao) {
      if (!cartao) return;
      cartaoAtual = cartao;
      if (!cartao.hasAttribute("tabindex")) cartao.setAttribute("tabindex", "-1");
      cartao.focus({ preventScroll: true });
      cartao.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }

    function andar(passo) {
      var lista = cartoes();
      if (!lista.length) return;
      var indice = cartaoAtual ? lista.indexOf(cartaoAtual) : -1;
      if (indice < 0) {
        focar(passo > 0 ? lista[0] : lista[lista.length - 1]);
        return;
      }
      var proximo = Math.min(lista.length - 1, Math.max(0, indice + passo));
      focar(lista[proximo]);
    }

    function decidir(numero) {
      if (!cartaoAtual || !document.body.contains(cartaoAtual)) return;
      var botoes = cartaoAtual.querySelectorAll(
        'form[data-revisao] button[name="status"], ' +
        'form[data-revisao-imagem] button[name="decisao"], ' +
        'form[data-perfil-falso] button[name="acao"]'
      );
      var botao = botoes[numero - 1];
      if (botao && !botao.disabled) botao.click();
    }

    document.addEventListener("focusin", function (evento) {
      var alvo = evento.target;
      var cartao = alvo && alvo.closest ? alvo.closest("[data-card-revisao]") : null;
      if (cartao) cartaoAtual = cartao;
    });

    document.addEventListener("keydown", function (evento) {
      if (evento.ctrlKey || evento.metaKey || evento.altKey) return;
      var alvo = evento.target;
      var tag = alvo && alvo.tagName ? alvo.tagName.toLowerCase() : "";
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (alvo && alvo.isContentEditable) return;
      var tecla = (evento.key || "").toLowerCase();
      if (tecla === "j") {
        evento.preventDefault();
        andar(1);
      } else if (tecla === "k") {
        evento.preventDefault();
        andar(-1);
      } else if (tecla === "1" || tecla === "2" || tecla === "3") {
        if (cartaoAtual && document.body.contains(cartaoAtual)) {
          evento.preventDefault();
          decidir(Number(tecla));
        }
      }
    });
  })();
})();
