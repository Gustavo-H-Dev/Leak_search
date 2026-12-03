/* Confirma cada plataforma salva no monitoramento (wizard e Meus dados).
   O envio do formulario abre um modal com os dados publicos do perfil e
   pergunta "Essa e a sua conta?". Sem JS o formulario continua funcionando
   como antes. */
(function () {
  "use strict";

  var modal = null;
  var pendente = null;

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

  function marcar(linha, confirmado) {
    if (confirmado) {
      linha.setAttribute("data-confirmado", chave(linha));
      status(linha, "Conta confirmada.", "sucesso");
    } else {
      linha.removeAttribute("data-confirmado");
      status(linha, "", "");
    }
  }

  function renderSugestoes(lista) {
    var caixa = el("[data-confirmar-sugestoes]");
    if (!caixa) return;
    caixa.innerHTML = "";
    if (!lista || !lista.length) {
      caixa.hidden = true;
      return;
    }
    caixa.hidden = false;
    var titulo = document.createElement("p");
    titulo.className = "ds-rotulo m-0";
    titulo.textContent = "Também encontramos estas contas na bio. Monitorar?";
    caixa.appendChild(titulo);
    lista.forEach(function (item) {
      var rotulo = document.createElement("label");
      rotulo.className = "flex items-center gap-2 text-sm";
      var caixaMarcar = document.createElement("input");
      caixaMarcar.type = "checkbox";
      caixaMarcar.value = item.plataforma + ":" + item.arroba;
      caixaMarcar.setAttribute("data-sugestao", "1");
      rotulo.appendChild(caixaMarcar);
      var nome = document.createElement("span");
      nome.textContent = item.plataforma_nome + " · @" + item.arroba;
      rotulo.appendChild(nome);
      caixa.appendChild(rotulo);
    });
  }

  function adicionarSugestoes(linha) {
    var caixa = el("[data-confirmar-sugestoes]");
    var form = linha ? linha.closest("form") : null;
    if (!caixa || !form) return;
    Array.prototype.forEach.call(
      caixa.querySelectorAll("input[type=checkbox]:checked"),
      function (marcado) {
        var chave = marcado.value;
        if (
          form.querySelector(
            "input[data-sugestao-adicionada='" + chave + "']"
          )
        )
          return;
        var partes = chave.split(":");
        ["plataforma", "arroba"].forEach(function (nome, indice) {
          var campo = document.createElement("input");
          campo.type = "hidden";
          campo.name = nome;
          campo.value = partes[indice];
          campo.setAttribute("data-sugestao-adicionada", chave);
          form.appendChild(campo);
        });
      }
    );
    caixa.hidden = true;
  }

  function preencher(dados) {
    renderSugestoes(dados.sugestoes);
    texto("[data-confirmar-plataforma]", dados.plataforma_nome);
    texto("[data-confirmar-nome]", dados.nome);
    texto("[data-confirmar-arroba]", "@" + dados.arroba);
    texto("[data-confirmar-bio]", dados.bio);
    texto("[data-confirmar-aviso]", dados.aviso);

    var dadosPublicos = [];
    if (dados.consulta && dados.fonte) dadosPublicos.push("Dados públicos: " + dados.fonte);
    if (dados.seguidores) dadosPublicos.push(dados.seguidores + " seguidores");
    if (dados.seguindo) dadosPublicos.push(dados.seguindo + " seguindo");
    if (dados.verificado) dadosPublicos.push("Perfil verificado");
    texto("[data-confirmar-dados]", dadosPublicos.join(" · "));

    var link = el("[data-confirmar-link]");
    if (link) link.href = dados.link || "#";

    var foto = el("[data-confirmar-foto]");
    if (foto) {
      if (dados.foto) {
        foto.src = dados.foto;
        foto.hidden = false;
      } else {
        foto.removeAttribute("src");
        foto.hidden = true;
      }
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
    corpo.append("plataforma", c.plataforma.value);
    corpo.append("arroba", c.arroba.value);
    corpo.append("csrf_token", token ? token.value : "");
    status(linha, "Consultando o perfil…", "");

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
          json: { erro: "Não foi possível consultar agora. Tente de novo." },
        };
      });
  }

  function confirmarLinha(linha, gatilho) {
    return consultar(linha).then(function (resultado) {
      if (!resultado.ok) {
        status(linha, resultado.json.erro || "Não foi possível consultar o perfil.", "erro");
        var c = campos(linha);
        if (c.arroba) c.arroba.focus();
        return false;
      }
      status(linha, "", "");
      return abrir(resultado.json.perfil, gatilho).then(function (confirmado) {
        if (confirmado) {
          adicionarSugestoes(linha);
          marcar(linha, true);
        } else {
          marcar(linha, false);
          var alvo = campos(linha).arroba;
          if (alvo) alvo.focus();
        }
        return !!confirmado;
      });
    });
  }

  document.addEventListener("submit", function (evento) {
    var form = evento.target.closest("[data-perfis-form]");
    if (!form || form.getAttribute("data-envio-confirmado") === "1") return;
    var linhas = linhasPreenchidas(form);
    if (!linhas.length) return;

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
      if (botao) botao.disabled = false;
      if (!ok) return;
      form.setAttribute("data-envio-confirmado", "1");
      HTMLFormElement.prototype.submit.call(form);
    });
  });

  document.addEventListener("click", function (evento) {
    if (!modal) return;
    if (evento.target.closest("[data-confirmar-sim]")) {
      evento.preventDefault();
      responder(true);
      return;
    }
    if (evento.target.closest("[data-confirmar-nao]")) {
      evento.preventDefault();
      responder(false);
    }
  });

  function esquecer(linha) {
    linha.removeAttribute("data-confirmado");
    status(linha, "", "");
  }

  document.addEventListener("input", function (evento) {
    var linha = evento.target.closest("[data-perfil-linha]");
    if (linha && evento.target.name === "arroba" && !confirmada(linha)) {
      esquecer(linha);
    }
  });

  document.addEventListener("change", function (evento) {
    var linha = evento.target.closest("[data-perfil-linha]");
    if (linha && evento.target.name === "plataforma") esquecer(linha);
  });

  document.addEventListener("DOMContentLoaded", function () {
    modal = document.getElementById("modal-confirmar-perfil");
    if (!modal) return;
    // Fechar pelo Esc ou pelo fundo tambem conta como "não".
    modal.addEventListener("ds:modal-fechado", function () {
      if (!pendente) return;
      var resolver = pendente;
      pendente = null;
      resolver(false);
    });
  });
})();
