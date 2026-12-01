"""Tela do Macuxi FDV · Simulador do banco do cliente (Tkinter, sem dependência além do Python).

Abas: Empresa (dados e integração), Dados (tabelas do banco simulado), Integração (testar, enviar, automático) e Histórico.
"""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import atualizar, config
from . import contrato as k
from .api import ClienteEntrada, ErroRede, Sincronizador, VERSAO_SIMULADOR, explicar
from .banco import Banco

AZUL = "#0B3B5C"


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"Macuxi FDV · Simulador do banco do cliente {VERSAO_SIMULADOR}")
        self.geometry("1200x720")
        self.minsize(980, 600)
        self.empresa = config.carregar()
        self.banco = Banco(config.pasta_dados() / "banco_cliente.sqlite3")
        self.fila: queue.Queue[str] = queue.Queue()
        self.acoes: queue.Queue = queue.Queue()  # o que a tarefa em fundo pede para a tela fazer
        self.atualizando = False
        self.sinc: Sincronizador | None = None
        self.rodando = False
        self.automatico = False
        self._estilo()
        abas = ttk.Notebook(self)
        abas.pack(fill="both", expand=True, padx=8, pady=8)
        self.aba_empresa = ttk.Frame(abas, padding=12)
        self.aba_dados = ttk.Frame(abas, padding=8)
        self.aba_integ = ttk.Frame(abas, padding=12)
        self.aba_hist = ttk.Frame(abas, padding=8)
        abas.add(self.aba_empresa, text="Empresa")
        abas.add(self.aba_dados, text="Dados")
        abas.add(self.aba_integ, text="Integração")
        abas.add(self.aba_hist, text="Histórico")
        self._montar_empresa()
        self._montar_dados()
        self._montar_integracao()
        self._montar_historico()
        self.after(300, self._ler_fila)
        if all(self.banco.contar(c) == 0 for c in k.ORDEM) and self.empresa.pasta_csv.exists():
            self.after(500, self._importar_pasta)

    def _estilo(self) -> None:
        s = ttk.Style(self)
        try:
            s.theme_use("vista")
        except tk.TclError:
            s.theme_use("clam")
        s.configure("Titulo.TLabel", font=("Segoe UI", 14, "bold"), foreground=AZUL)
        s.configure("Treeview", rowheight=22)

    # ------------------------------------------------------------------------------------------------------- Empresa
    def _montar_empresa(self) -> None:
        f = self.aba_empresa
        ttk.Label(f, text="Empresa simulada (o cliente do ERP)", style="Titulo.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.vars: dict[str, tk.StringVar] = {}
        campos = [("razao_social", "Razão social"), ("nome_fantasia", "Nome fantasia"), ("cnpj", "CNPJ"), ("codigo_empresa_erp", "Código da empresa no ERP"),
                  ("cidade", "Cidade"), ("uf", "UF")]
        integ = [("erp_url", "Endereço do ERP"), ("conector_id", "Código do conector"), ("intervalo_min", "Envio automático a cada (min)"),
                 ("pasta_mockup", "Pasta dos CSV (vazio = mockup-data ao lado do programa)")]
        linha = 1
        for nome, rot in campos:
            self._campo(f, linha, nome, rot)
            linha += 1
        ttk.Label(f, text="Integração com o Macuxi ERP", style="Titulo.TLabel").grid(row=linha, column=0, columnspan=2, sticky="w", pady=(16, 8))
        linha += 1
        for nome, rot in integ:
            self._campo(f, linha, nome, rot)
            linha += 1
        ttk.Label(f, text="Chave da API").grid(row=linha, column=0, sticky="w", pady=3)
        self.var_chave = tk.StringVar()
        ttk.Entry(f, textvariable=self.var_chave, show="•", width=60).grid(row=linha, column=1, sticky="w")
        linha += 1
        self.lbl_chave = ttk.Label(f, text=f"Guardada: {config.prefixo(config.ler_chave(self.empresa.conector_id))}", foreground="#555")
        self.lbl_chave.grid(row=linha, column=1, sticky="w")
        linha += 1
        b = ttk.Frame(f)
        b.grid(row=linha, column=1, sticky="w", pady=12)
        ttk.Button(b, text="Salvar", command=self._salvar_empresa).pack(side="left")
        ttk.Button(b, text="Escolher pasta dos CSV…", command=self._escolher_pasta).pack(side="left", padx=6)
        ttk.Label(f, text="A chave fica no Gerenciador de Credenciais do Windows, nunca em arquivo. A tela mostra só os 8 primeiros caracteres.",
                  foreground="#555").grid(row=linha + 1, column=0, columnspan=2, sticky="w")

    def _campo(self, f, linha: int, nome: str, rotulo: str) -> None:
        ttk.Label(f, text=rotulo).grid(row=linha, column=0, sticky="w", pady=3, padx=(0, 12))
        v = tk.StringVar(value=str(getattr(self.empresa, nome)))
        self.vars[nome] = v
        ttk.Entry(f, textvariable=v, width=60).grid(row=linha, column=1, sticky="w")

    def _salvar_empresa(self) -> None:
        for nome, v in self.vars.items():
            valor = v.get().strip()
            setattr(self.empresa, nome, int(valor or 15) if nome == "intervalo_min" else valor)
        if not k.cnpj_valido(self.empresa.cnpj):
            messagebox.showwarning("CNPJ", "O CNPJ da empresa simulada está com dígito inválido (só aviso; a empresa foi salva).")
        config.salvar(self.empresa)
        if self.var_chave.get().strip():
            no_cofre = config.gravar_chave(self.empresa.conector_id, self.var_chave.get().strip())
            self.var_chave.set("")
            if not no_cofre:
                messagebox.showinfo("Chave", "O cofre do Windows não respondeu: a chave vale só até fechar o programa.")
        self.lbl_chave.config(text=f"Guardada: {config.prefixo(config.ler_chave(self.empresa.conector_id))}")
        self._log("Empresa salva.")

    def _escolher_pasta(self) -> None:
        p = filedialog.askdirectory(title="Pasta com os CSV (mockup-data)")
        if p:
            self.vars["pasta_mockup"].set(p)

    # ------------------------------------------------------------------------------------------------------- Dados
    def _montar_dados(self) -> None:
        f = self.aba_dados
        topo = ttk.Frame(f)
        topo.pack(fill="x")
        ttk.Label(topo, text="Cadastro:").pack(side="left")
        self.var_cad = tk.StringVar(value=k.ROTULOS[k.ORDEM[0]])
        cb = ttk.Combobox(topo, textvariable=self.var_cad, values=[k.ROTULOS[c] for c in k.ORDEM], state="readonly", width=24)
        cb.pack(side="left", padx=6)
        cb.bind("<<ComboboxSelected>>", lambda _e: self._listar())
        ttk.Label(topo, text="Buscar:").pack(side="left", padx=(12, 0))
        self.var_busca = tk.StringVar()
        e = ttk.Entry(topo, textvariable=self.var_busca, width=28)
        e.pack(side="left", padx=6)
        e.bind("<Return>", lambda _e: self._listar())
        for rot, cmd in [("Novo", self._novo), ("Editar", self._editar), ("Inativar", self._inativar), ("Excluir", self._excluir),
                         ("Conferir", self._conferir), ("Importar pasta CSV", self._importar_pasta), ("Exportar CSV", self._exportar)]:
            ttk.Button(topo, text=rot, command=cmd).pack(side="left", padx=2)
        self.lbl_total = ttk.Label(f, text="")
        self.lbl_total.pack(anchor="w", pady=4)
        quadro = ttk.Frame(f)
        quadro.pack(fill="both", expand=True)
        self.grade = ttk.Treeview(quadro, show="headings", selectmode="browse")
        sy = ttk.Scrollbar(quadro, orient="vertical", command=self.grade.yview)
        sx = ttk.Scrollbar(quadro, orient="horizontal", command=self.grade.xview)
        self.grade.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.grade.grid(row=0, column=0, sticky="nsew")
        sy.grid(row=0, column=1, sticky="ns")
        sx.grid(row=1, column=0, sticky="ew")
        quadro.rowconfigure(0, weight=1)
        quadro.columnconfigure(0, weight=1)
        self.grade.bind("<Double-1>", lambda _e: self._editar())
        self._listar()

    def _cad(self) -> str:
        return next(c for c in k.ORDEM if k.ROTULOS[c] == self.var_cad.get())

    def _listar(self) -> None:
        cad = self._cad()
        cols = k.colunas(cad)
        self.grade.delete(*self.grade.get_children())
        self.grade["columns"] = cols
        for c in cols:
            self.grade.heading(c, text=c)
            self.grade.column(c, width=150 if c not in ("ativo",) else 50, stretch=False)
        linhas = self.banco.linhas(cad, self.var_busca.get().strip(), 1000)
        for ln in linhas:
            self.grade.insert("", "end", iid=ln["external_id"], values=[k.valor_exibido(c, ln.get(c)) for c in cols])
        total = self.banco.contar(cad)
        self.lbl_total.config(text=f"{k.ROTULOS[cad]}: {total} registro(s)" + (f" · mostrando {len(linhas)}" if len(linhas) < total else ""))

    def _selecionado(self) -> dict | None:
        sel = self.grade.selection()
        if not sel:
            messagebox.showinfo("Dados", "Selecione uma linha.")
            return None
        cad = self._cad()
        return next((ln for ln in self.banco.linhas(cad, sel[0], 50) if ln["external_id"] == sel[0]), None)

    def _novo(self) -> None:
        self._formulario({c: "" for c in k.colunas(self._cad())}, novo=True)

    def _editar(self) -> None:
        ln = self._selecionado()
        if ln:
            self._formulario(ln, novo=False)

    def _formulario(self, linha: dict, novo: bool) -> None:
        cad = self._cad()
        jan = tk.Toplevel(self)
        jan.title(("Novo · " if novo else "Editar · ") + k.ROTULOS[cad])
        jan.transient(self)
        corpo = ttk.Frame(jan, padding=12)
        corpo.pack(fill="both", expand=True)
        vs: dict[str, tk.StringVar] = {}
        obrig = {c.nome for c in k.CAMPOS[cad] if c.obrigatorio} | {"external_id"}
        for i, c in enumerate(col for col in k.colunas(cad) if col != "alterado_em"):
            ttk.Label(corpo, text=c + (" *" if c in obrig else "")).grid(row=i, column=0, sticky="w", pady=2, padx=(0, 8))
            vs[c] = tk.StringVar(value=linha.get(c) or ("1" if c == "ativo" and novo else ""))
            ent = ttk.Entry(corpo, textvariable=vs[c], width=50)
            ent.grid(row=i, column=1, sticky="w")
            if c == "external_id" and not novo:
                ent.state(["disabled"])
        dica = "Booleanos: 1/0 · Listas: BOLETO|PIX · Datas: AAAA-MM-DD · Valores em centavos (2899 = R$ 28,99)"
        ttk.Label(corpo, text=dica, foreground="#555").grid(row=99, column=0, columnspan=2, sticky="w", pady=(8, 0))

        def gravar() -> None:
            dados = {c: v.get().strip() for c, v in vs.items()}
            _, erros = k.para_registro(cad, dados)
            if erros and not messagebox.askyesno("Conferência", "O ERP vai recusar esta linha:\n\n" + "\n".join(erros) + "\n\nGravar mesmo assim?"):
                return
            self.banco.gravar(cad, dados)
            jan.destroy()
            self._listar()

        ttk.Button(corpo, text="Gravar", command=gravar).grid(row=100, column=1, sticky="e", pady=10)

    def _inativar(self) -> None:
        ln = self._selecionado()
        if ln and messagebox.askyesno("Inativar", f"Inativar {ln['external_id']}? O ERP recebe a linha com ativo = não."):
            self.banco.inativar(self._cad(), ln["external_id"])
            self._listar()

    def _excluir(self) -> None:
        ln = self._selecionado()
        if ln and messagebox.askyesno("Excluir", f"Excluir {ln['external_id']} só do banco simulado?\nNo ERP ele continua; para tirar de lá, use Inativar."):
            self.banco.excluir(self._cad(), ln["external_id"])
            self._listar()

    def _conferir(self) -> None:
        cad = self._cad()
        problemas: dict[str, int] = {}
        total = 0
        for ln in self.banco.linhas(cad, "", 10**9):
            _, erros = k.para_registro(cad, ln)
            total += 1
            for e in erros:
                problemas[e] = problemas.get(e, 0) + 1
        if not problemas:
            messagebox.showinfo("Conferência", f"{k.ROTULOS[cad]}: {total} linha(s) no formato do ERP.")
        else:
            messagebox.showwarning("Conferência", f"{k.ROTULOS[cad]}: problemas em {total} linha(s):\n\n" + "\n".join(f"{n} × {e}" for e, n in sorted(problemas.items())))

    def _importar_pasta(self) -> None:
        pasta = self.empresa.pasta_csv
        if not pasta.exists():
            messagebox.showwarning("Importar", f"Pasta não encontrada: {pasta}")
            return
        res = self.banco.importar_pasta(pasta)
        txt = "; ".join(f"{k.ROTULOS[c]}: {r['novas']} novas, {r['alteradas']} alteradas" for c, r in res.items() if r["novas"] or r["alteradas"])
        self._log("Importação da pasta: " + (txt or "nada mudou"))
        self._listar()

    def _exportar(self) -> None:
        pasta = filedialog.askdirectory(title="Exportar os CSV para…")
        if pasta:
            n = sum(self.banco.exportar_csv(c, Path(pasta) / f"{c}.csv") for c in k.ORDEM)
            self._log(f"Exportados {n} registros para {pasta}.")

    # ------------------------------------------------------------------------------------------------------- Integração
    def _montar_integracao(self) -> None:
        f = self.aba_integ
        ttk.Label(f, text="Integração com o Macuxi ERP (/v1/entrada)", style="Titulo.TLabel").pack(anchor="w")
        a = ttk.Frame(f)
        a.pack(anchor="w", pady=(8, 0))
        self.bt_atualizar = ttk.Button(a, text="Atualizar banco de dados", command=self._atualizar_banco)
        self.bt_atualizar.pack(side="left")
        ttk.Label(a, text="Baixa o catálogo e a BAP Central, mostra o que mudou e só grava depois do seu OK (clientes e vendedores com nomes fictícios).",
                  foreground="#555").pack(side="left", padx=8)
        b = ttk.Frame(f)
        b.pack(anchor="w", pady=8)
        ttk.Button(b, text="Testar conexão", command=self._testar).pack(side="left")
        ttk.Button(b, text="Ver pendências", command=self._pendencias).pack(side="left", padx=6)
        self.bt_enviar = ttk.Button(b, text="Enviar agora", command=self._enviar)
        self.bt_enviar.pack(side="left", padx=6)
        self.bt_auto = ttk.Button(b, text="Ligar envio automático", command=self._alternar_auto)
        self.bt_auto.pack(side="left", padx=6)
        ttk.Button(b, text="Parar", command=self._parar).pack(side="left", padx=6)
        self.lbl_estado = ttk.Label(f, text="Parado.")
        self.lbl_estado.pack(anchor="w")
        self.txt = tk.Text(f, height=28, wrap="word", state="disabled", font=("Consolas", 10))
        self.txt.pack(fill="both", expand=True, pady=8)

    def _cliente(self) -> ClienteEntrada | None:
        chave = config.ler_chave(self.empresa.conector_id)
        if not chave:
            messagebox.showwarning("Chave", "Informe a chave da API na aba Empresa e clique em Salvar.")
            return None
        return ClienteEntrada(self.empresa.erp_url, self.empresa.conector_id, chave)

    def _em_fundo(self, alvo) -> None:
        threading.Thread(target=alvo, daemon=True).start()

    def _testar(self) -> None:
        cli = self._cliente()
        if not cli:
            return

        def rodar() -> None:
            try:
                r = cli.sinal()
                self.fila.put("Conexão OK: o ERP respondeu o sinal." if r.status == 200 else f"Conexão recusada: {explicar(r)}")
            except ErroRede as e:
                self.fila.put(str(e))
        self._em_fundo(rodar)

    def _pendencias(self) -> None:
        cli = self._cliente()
        if not cli:
            return

        def rodar() -> None:
            try:
                linhas = []
                for c in k.ORDEM:
                    r = cli.cursor(c)
                    if r.status != 200:
                        self.fila.put(f"{k.ROTULOS[c]}: {explicar(r)}")
                        return
                    linhas.append(f"{k.ROTULOS[c]}: {self.banco.pendentes(c, (r.json or {}).get('cursor'))} a enviar")
                self.fila.put("Pendências: " + " · ".join(linhas))
            except ErroRede as e:
                self.fila.put(str(e))
        self._em_fundo(rodar)

    def _enviar(self) -> None:
        if self.rodando or self.atualizando:
            return
        cli = self._cliente()
        if not cli:
            return
        self.rodando = True
        self.sinc = Sincronizador(Banco(self.banco.caminho), cli, aviso=self.fila.put)

        def rodar() -> None:
            try:
                self.fila.put("Envio iniciado.")
                res = self.sinc.rodada()
                self.fila.put("Envio concluído." + (f" Parados: {', '.join(k.ROTULOS[c] for c in res['parados'])}." if res["parados"] else ""))
            except ErroRede as e:
                self.fila.put(str(e))
            finally:
                self.rodando = False
        self._em_fundo(rodar)

    def _atualizar_banco(self) -> None:
        """Baixa e compara em fundo; mostra o resumo e só grava depois da confirmação."""
        if self.atualizando or self.rodando:
            messagebox.showinfo("Atualizar banco de dados", "Espere terminar o que está em andamento (atualização ou envio).")
            return
        self.atualizando = True
        self.bt_atualizar.state(["disabled"])
        banco = Banco(self.banco.caminho)

        def rodar() -> None:
            try:
                self.fila.put("Atualização do banco: baixando as bases…")
                planos, conv = atualizar.preparar(banco, aviso=self.fila.put)
                self.acoes.put(lambda: self._confirmar_atualizacao(banco, planos, conv))
            except atualizar.FonteIndisponivel as e:
                self.acoes.put(lambda msg=str(e): self._fim_atualizacao(banco, msg, erro=True))
            except Exception as e:  # noqa: BLE001 - a tela não pode quebrar
                self.acoes.put(lambda msg=f"Atualização interrompida ({type(e).__name__}). O banco ficou como estava.": self._fim_atualizacao(banco, msg, erro=True))
        self._em_fundo(rodar)

    def _confirmar_atualizacao(self, banco: Banco, planos: dict, conv) -> None:
        total = sum(p.mudancas for p in planos.values())
        texto = atualizar.resumo(planos, conv.avisos)
        if total == 0:
            self._fim_atualizacao(banco, "Atualização do banco: nada mudou desde a última vez.")
            messagebox.showinfo("Atualizar banco de dados", "Nada mudou desde a última atualização.\n\n" + texto)
            return
        if not self._perguntar_atualizacao(planos, conv.avisos):
            self._fim_atualizacao(banco, "Atualização do banco cancelada: nada foi gravado.")
            return

        def gravar() -> None:
            try:
                n = atualizar.aplicar(banco, planos)
                msg = f"Banco atualizado: {n} registro(s) gravado(s). Clique em Enviar agora para mandar só a diferença ao ERP."
                self.acoes.put(lambda: self._fim_atualizacao(banco, msg))
            except Exception as e:  # noqa: BLE001
                self.acoes.put(lambda msg=f"Não deu para gravar ({type(e).__name__}). O banco ficou como estava.": self._fim_atualizacao(banco, msg, erro=True))
        self._em_fundo(gravar)

    def _perguntar_atualizacao(self, planos: dict, avisos: list[str]) -> bool:
        """Janela com o resumo por cadastro (só números) e os botões Gravar e Cancelar."""
        jan = tk.Toplevel(self)
        self._janela_resumo = jan
        jan.title("Atualizar banco de dados")
        jan.transient(self)
        corpo = ttk.Frame(jan, padding=12)
        corpo.pack(fill="both", expand=True)
        ttk.Label(corpo, text="O que muda no banco do Simulador", style="Titulo.TLabel").pack(anchor="w")
        ttk.Label(corpo, text="Nada foi gravado ainda. Confira e clique em Gravar.", foreground="#555").pack(anchor="w", pady=(0, 8))
        cols = ["cadastro", "novos", "alterados", "inativados", "iguais", "ignoradas"]
        rot = {"cadastro": "Cadastro", "novos": "Novos", "alterados": "Alterados", "inativados": "Inativados", "iguais": "Iguais",
               "ignoradas": "Ignoradas na fonte"}
        grade = ttk.Treeview(corpo, columns=cols, show="headings", height=len(planos) + 1, selectmode="none")
        for c in cols:
            grade.heading(c, text=rot[c], anchor="w" if c == "cadastro" else "e")
            grade.column(c, width=190 if c == "cadastro" else (150 if c == "ignoradas" else 95), anchor="w" if c == "cadastro" else "e", stretch=False)
        soma = [0, 0, 0, 0, 0]
        for cad, pl in planos.items():
            nums = [len(pl.novos), len(pl.alterados), len(pl.inativar), pl.iguais, pl.descartadas]
            soma = [a + b for a, b in zip(soma, nums)]
            grade.insert("", "end", values=[k.ROTULOS[cad], *[f"{n:,}".replace(",", ".") for n in nums]])
        grade.insert("", "end", values=["Total", *[f"{n:,}".replace(",", ".") for n in soma]], tags=("total",))
        grade.tag_configure("total", font=("Segoe UI", 9, "bold"))
        grade.pack(fill="x")
        total = sum(pl.mudancas for pl in planos.values())
        ttk.Label(corpo, text=f"A gravar: {total:,} registro(s).".replace(",", "."), font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(8, 0))
        if total > atualizar.AVISO_ACIMA_DE:
            ttk.Label(corpo, text=f"Atenção: passa de {atualizar.AVISO_ACIMA_DE:,} registros; o envio ao ERP vai em vários lotes de até 5.000.".replace(",", "."),
                      foreground="#B00020").pack(anchor="w")
        for av in avisos:
            ttk.Label(corpo, text=av + ".", foreground="#555").pack(anchor="w")
        ttk.Label(corpo, text="Depois de gravar, clique em Enviar agora: vai ao ERP só o que mudou. O que sumiu da fonte fica inativo (ativo = 0).",
                  foreground="#555", wraplength=760).pack(anchor="w", pady=(6, 0))
        resposta = {"ok": False}

        def fechar(ok: bool) -> None:
            resposta["ok"] = ok
            jan.destroy()
        botoes = ttk.Frame(corpo)
        botoes.pack(anchor="e", pady=(12, 0))
        ttk.Button(botoes, text="Gravar", command=lambda: fechar(True)).pack(side="left", padx=4)
        ttk.Button(botoes, text="Cancelar", command=lambda: fechar(False)).pack(side="left")
        jan.protocol("WM_DELETE_WINDOW", lambda: fechar(False))
        jan.grab_set()
        self.wait_window(jan)
        return resposta["ok"]

    def _fim_atualizacao(self, banco: Banco, msg: str, erro: bool = False) -> None:
        banco.con.close()
        self.atualizando = False
        self.bt_atualizar.state(["!disabled"])
        self._log(msg)
        if erro:
            messagebox.showwarning("Atualizar banco de dados", msg)
        else:
            self._listar()

    def _alternar_auto(self) -> None:
        self.automatico = not self.automatico
        self.bt_auto.config(text="Desligar envio automático" if self.automatico else "Ligar envio automático")
        self._log(f"Envio automático {'ligado' if self.automatico else 'desligado'} (a cada {self.empresa.intervalo_min} min).")
        if self.automatico:
            self._tique()

    def _tique(self) -> None:
        if not self.automatico:
            return
        self._enviar()
        self.after(max(1, int(self.empresa.intervalo_min)) * 60_000, self._tique)

    def _parar(self) -> None:
        self.automatico = False
        self.bt_auto.config(text="Ligar envio automático")
        if self.sinc:
            self.sinc.cancelado = True
        self._log("Parada pedida: o lote em andamento termina no ERP; nada novo é enviado.")

    # ------------------------------------------------------------------------------------------------------- Histórico
    def _montar_historico(self) -> None:
        f = self.aba_hist
        b = ttk.Frame(f)
        b.pack(fill="x")
        ttk.Button(b, text="Atualizar", command=self._listar_hist).pack(side="left")
        ttk.Label(b, text="Clique duas vezes num lote para ver os erros por linha.").pack(side="left", padx=8)
        cols = ["em", "cadastro", "lote_id", "status", "recebidas", "novas", "atualizadas", "inalteradas", "obsoletas", "com_erro"]
        self.hist = ttk.Treeview(f, columns=cols, show="headings")
        rotulos = {"em": "Data e hora", "cadastro": "Cadastro", "lote_id": "Lote", "status": "Situação", "recebidas": "Recebidas", "novas": "Novas",
                   "atualizadas": "Atualizadas", "inalteradas": "Iguais", "obsoletas": "Antigas", "com_erro": "Com erro"}
        for c in cols:
            self.hist.heading(c, text=rotulos[c])
            self.hist.column(c, width=110 if c not in ("lote_id", "em") else 200, stretch=False)
        self.hist.pack(fill="both", expand=True, pady=6)
        self.hist.bind("<Double-1>", self._ver_erros)
        self._listar_hist()

    def _listar_hist(self) -> None:
        self.hist.delete(*self.hist.get_children())
        for i, h in enumerate(self.banco.historico()):
            valores = [h.get(c) if h.get(c) is not None else "" for c in self.hist["columns"]]
            valores[0] = k.data_hora_local(valores[0])
            valores[1] = k.ROTULOS.get(valores[1], valores[1])
            self.hist.insert("", "end", iid=str(i), values=valores)

    def _ver_erros(self, _e) -> None:
        sel = self.hist.selection()
        if not sel:
            return
        lote = self.hist.item(sel[0], "values")[2]
        erros = self.banco.erros(lote)
        txt = "\n".join(f"{e['external_id']} · {e['campo']} · {e['codigo']} · {e['mensagem']}" for e in erros[:100]) or "Sem erros por linha."
        messagebox.showinfo(f"Erros do lote {lote[:8]}", txt)

    # ------------------------------------------------------------------------------------------------------- log
    def _log(self, msg: str) -> None:
        from datetime import datetime
        self.txt.config(state="normal")
        self.txt.insert("end", f"{datetime.now():%d/%m %H:%M:%S}  {msg}\n")
        self.txt.see("end")
        self.txt.config(state="disabled")
        self.lbl_estado.config(text=msg[:140])

    def _ler_fila(self) -> None:
        mudou = False
        while not self.fila.empty():
            self._log(self.fila.get())
            mudou = True
        if mudou:
            self._listar_hist()
        while not self.acoes.empty():
            self.acoes.get()()
        self.after(300, self._ler_fila)


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
