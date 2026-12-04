/* Prévia das consultas da estratégia de busca.
 *
 * O formulário inteiro é enviado como form-urlencoded para a rota de prévia;
 * o servidor lê os mesmos campos do salvar, então a prévia nunca diverge da
 * configuração que seria gravada. As consultas aparecem separadas por modo
 * (varredura inicial e monitoramento contínuo).
 */
(function () {
  const form = document.getElementById("form-estrategia");
  if (!form) return;

  const listas = {
    inicial: document.getElementById("previa-lista-inicial"),
    continuo: document.getElementById("previa-lista-continuo"),
  };
  const totais = {
    inicial: document.getElementById("previa-total-inicial"),
    continuo: document.getElementById("previa-total-continuo"),
  };
  const avisos = document.getElementById("previa-avisos");
  const botao = document.getElementById("previa-atualizar");
  const meta = document.querySelector('meta[name="csrf-token"]');
  const token = meta ? meta.content : "";
  let espera = null;

  function desenharLista(alvo, consultas) {
    alvo.innerHTML = "";
    for (const item of consultas || []) {
      const linha = document.createElement("li");
      linha.className = "ds-lista__item";

      const caixa = document.createElement("div");
      caixa.className = "min-w-0";
      const codigo = document.createElement("code");
      codigo.className = "break-all";
      codigo.textContent = item.consulta;
      caixa.appendChild(codigo);

      const selos = document.createElement("div");
      selos.className = "flex flex-wrap items-center gap-1";
      if (item.origem) {
        const origem = document.createElement("span");
        origem.className = "ds-badge ds-badge--neutro";
        origem.textContent = item.origem;
        selos.appendChild(origem);
      }
      const selo = document.createElement("span");
      selo.className = "ds-badge ds-badge--neutro";
      selo.textContent = item.rotulo || item.modelo;
      selos.appendChild(selo);

      linha.appendChild(caixa);
      linha.appendChild(selos);
      alvo.appendChild(linha);
    }
  }

  function desenhar(dados) {
    const modos = dados.modos || { inicial: dados.consultas || [], continuo: [] };
    for (const chave of ["inicial", "continuo"]) {
      if (!listas[chave]) continue;
      desenharLista(listas[chave], modos[chave]);
      if (totais[chave]) {
        const total = (modos[chave] || []).length;
        const provedores = (dados.provedores || []).length || 1;
        const chamadas =
          (dados.chamadas && dados.chamadas[chave]) || total * provedores;
        totais[chave].textContent =
          total + " consulta(s) · " + provedores + " provedor(es) · " +
          chamadas + " chamada(s) para o exemplo.";
      }
    }
    if (avisos) {
      const texto = (dados.avisos || []).join(" ");
      avisos.textContent = texto;
      avisos.hidden = !texto;
    }
  }

  async function atualizar() {
    if (botao) {
      botao.disabled = true;
      botao.textContent = "Atualizando…";
    }
    try {
      const corpo = new URLSearchParams(new FormData(form)).toString();
      const resposta = await fetch("/admin/estrategias/previa", {
        method: "POST",
        headers: {
          "X-CSRFToken": token,
          "Content-Type": "application/x-www-form-urlencoded",
        },
        body: corpo,
      });
      if (!resposta.ok) throw new Error(String(resposta.status));
      desenhar(await resposta.json());
    } catch (erro) {
      if (avisos) {
        avisos.textContent = "Não foi possível atualizar a prévia agora.";
        avisos.hidden = false;
      }
    } finally {
      if (botao) {
        botao.disabled = false;
        botao.textContent = "Atualizar prévia";
      }
    }
  }

  if (botao) botao.addEventListener("click", atualizar);
  form.addEventListener("input", function () {
    clearTimeout(espera);
    espera = setTimeout(atualizar, 500);
  });
})();
