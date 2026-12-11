"""Tela do Macuxi ERP · Simulador do banco do cliente (Tkinter, sem dependência além do Python).

3 abas (MENOS É MAIS):
- Empresa: empresa simulada, integração, envio automático (liga/desliga + minutos), pastas e chave no cofre (8 chars).
- Endpoints: catálogo REST v1 com colunas HTTP e Status, painel contextual (Dados do recurso ou JSON),
  opções Zerar banco local / Carga completa e rodapé único (Enviar, Receber, Testar tudo, Ações ▾, Parar).
- Log: histórico por dia e por endpoint, resumo do período, pendências a enviar, log da sessão, erros por linha, exportar TXT e trava 30%.
"""
from __future__ import annotations

import json
import os
import queue
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import config
from . import contrato as k
from . import endpoints as ep
from .api import (
    ClienteApi,
    ErroAmigavel,
    ErroModoApi,
    ErroRede,
    OperadorUnitario,
    ResultadoSimulacaoEndpoint,
    SimuladorEndpoints,
    Sincronizador,
    SincronizadorRecebimento,
    VERSAO_SIMULADOR,
    explicar,
    resumir_saude,
)
from .banco import Banco, formatar_historico_txt, parsear_data_filtro
from .bapcentral import SincronizadorBapCentral, garantir_repo_bap_central
from .marca import MACUXI_SIMBOLO_NEGATIVO_PNG_B64


def _fmt_int(valor: int) -> str:
    return f"{int(valor):,}".replace(",", ".")


# Paleta oficial da marca Macuxi (Manual da Marca v1 §3)
AZUL_NOITE = "#1E3350"
GRAFITE_HOVER = "#2B3743"
PEROLA = "#F8F6F1"
BRANCO = "#FFFFFF"
GRAFITE = "#16202A"
TEXTO_SEC = "#4A5562"
TEXTO_APOIO = "#5B6673"
TEXTO_FAIXA = "#C9CED5"
SOL_CLARO = "#F59A52"
AZUL_SUAVE = "#DFE2E6"
NEVOA = "#ECEEF1"
BORDA_CAMPO = "#7A8593"
VERDE = "#1D6B4F"
VERDE_BG = "#E2F1EA"
AMBAR = "#7A4F00"
AMBAR_BG = "#FFF1D6"
VERMELHO = "#A8261B"
VERMELHO_BG = "#FDE8E6"

REC_PARA_CAD = {v: c for c, v in k.RECURSO_REST.items()}
REC_PARA_RETORNO = {v: t for t, v in k.TABELA_PARA_RECURSO_RETORNO.items()}

# Sem repetir o método HTTP que já aparece na coluna Endpoint
ROTULO_OPERACAO = {
    "lote": "Lote",
    "lote_completo": "Lote completo",
    "lote_legado": "Lote legado",
    "unitario_post": "Unitário",
    "unitario_patch": "Unitário",
    "unitario_put": "Unitário",
    "unitario_delete": "Unitário",
    "recebimento_get": "Recebimento",
    "simulacao_get": "Endpoint",
    "simulacao_post": "Endpoint",
    "simulacao_patch": "Endpoint",
    "simulacao_put": "Endpoint",
    "simulacao_delete": "Endpoint",
}

FILTRO_OPERACAO = {
    "Todas": "todas",
    "Lote": "lote",
    "Unitário": "unitario",
    "Recebimento": "recebimento",
    "Endpoint": "simulacao",
}


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"Macuxi ERP · Simulador v{VERSAO_SIMULADOR}")
        self.geometry("1200x720")
        self.minsize(980, 600)
        self.configure(bg=PEROLA)

        self.empresa = config.carregar()
        self.banco = Banco(config.pasta_dados() / "banco_cliente.sqlite3")
        self.fila: queue.Queue[object] = queue.Queue()
        self.sinc: Sincronizador | None = None
        self.sinc_receb: SincronizadorRecebimento | None = None
        self.sinc_bap: SincronizadorBapCentral | None = None
        self.rodando = False
        self.automatico = bool(self.empresa.envio_automatico)
        self._after_auto_id: str | None = None

        self._historico_atual: list[dict] = []
        self._endpoints_filtrados: list[ep.EspecificacaoEndpoint] = []
        self._resultados_endpoints: dict[str, ResultadoSimulacaoEndpoint] = {}
        self._status_recurso: dict[str, tuple[bool, str]] = {}
        self._sinal_status: tuple[bool, str] | None = None
        self._endpoint_atual: ep.EspecificacaoEndpoint | None = None
        self._preferencia_painel_dir: str = "dados"  # preferência explícita do usuário
        self._modo_painel_dir: str = "dados"  # modo efetivo exibido agora ("dados" | "json")
        self._erro_403_atual: ErroAmigavel | None = None

        self._estilo()
        self._montar_cabecalho_marca()

        self.abas = ttk.Notebook(self)
        self.abas.pack(fill="both", expand=True, padx=10, pady=(8, 10))
        self.aba_empresa = ttk.Frame(self.abas, padding=10)
        self.aba_endpoints = ttk.Frame(self.abas, padding=10)
        self.aba_log = ttk.Frame(self.abas, padding=10)
        self.abas.add(self.aba_empresa, text="Empresa")
        self.abas.add(self.aba_endpoints, text="Endpoints")
        self.abas.add(self.aba_log, text="Log")

        self._montar_empresa()
        self._montar_endpoints()
        self._montar_log()
        self._atualizar_cabecalhos_modo()
        self._atualizar_estado_execucao()
        self.abas.select(self.aba_endpoints)

        self.after(300, self._ler_fila)
        if all(self.banco.contar(c) == 0 for c in k.ORDEM) and self.empresa.pasta_csv.exists():
            self.after(500, self._importar_pasta)
        if self.empresa.pasta_bap_central and not os.environ.get("PYTEST_CURRENT_TEST"):
            self.after(700, self._atualizar_repo_bap_ao_abrir)
        if self.automatico and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._agendar_proximo_envio_auto()

    # ------------------------------------------------------------------------------------------------------- Estilo e Marca
    def _estilo(self) -> None:
        s = ttk.Style(self)
        s.theme_use("clam")

        fonte_base = ("Segoe UI", 10)
        fonte_bold = ("Segoe UI", 10, "bold")
        fonte_apoio = ("Segoe UI", 9)

        s.configure(".", font=fonte_base, background=PEROLA, foreground=GRAFITE)
        s.configure("TFrame", background=PEROLA)
        s.configure("TLabel", background=PEROLA, foreground=GRAFITE, font=fonte_base)
        s.configure("Apoio.TLabel", background=PEROLA, foreground=TEXTO_APOIO, font=fonte_apoio)
        s.configure("Sec.TLabel", background=PEROLA, foreground=TEXTO_SEC, font=fonte_bold)

        s.configure("TLabelframe", background=BRANCO, bordercolor=AZUL_SUAVE, lightcolor=AZUL_SUAVE, darkcolor=AZUL_SUAVE, relief="solid", borderwidth=1)
        s.configure("TLabelframe.Label", background=BRANCO, foreground=AZUL_NOITE, font=fonte_bold)
        s.configure("Card.TFrame", background=BRANCO)
        s.configure("Card.TLabel", background=BRANCO, foreground=GRAFITE, font=fonte_base)
        s.configure("CardApoio.TLabel", background=BRANCO, foreground=TEXTO_APOIO, font=fonte_apoio)
        s.configure("Card.TRadiobutton", background=BRANCO, foreground=GRAFITE, font=fonte_base)
        s.map("Card.TRadiobutton", background=[("active", BRANCO)])
        s.configure("Card.TCheckbutton", background=BRANCO, foreground=GRAFITE, font=fonte_base)
        s.map("Card.TCheckbutton", background=[("active", BRANCO)])

        s.configure("TCheckbutton", background=PEROLA, foreground=GRAFITE, font=fonte_base)
        s.map("TCheckbutton", background=[("active", PEROLA)], foreground=[("disabled", TEXTO_APOIO)])
        s.configure("TSeparator", background=AZUL_SUAVE)

        s.configure("TEntry", fieldbackground=BRANCO, foreground=GRAFITE, bordercolor=BORDA_CAMPO, lightcolor=BORDA_CAMPO, darkcolor=BORDA_CAMPO, padding=(6, 4))
        s.map("TEntry", bordercolor=[("focus", AZUL_NOITE)], fieldbackground=[("disabled", NEVOA)], foreground=[("disabled", TEXTO_APOIO)])
        s.configure("TCombobox", fieldbackground=BRANCO, background=NEVOA, foreground=GRAFITE, bordercolor=BORDA_CAMPO, arrowcolor=GRAFITE, padding=(6, 4))
        s.map("TCombobox", fieldbackground=[("readonly", BRANCO), ("disabled", NEVOA)], foreground=[("disabled", TEXTO_APOIO)], bordercolor=[("focus", AZUL_NOITE)])

        # Hierarquia de botões com mapeamento completo de borda (bordercolor + lightcolor + darkcolor) em estado disabled
        s.configure("TButton", background=BRANCO, foreground=GRAFITE, bordercolor=BORDA_CAMPO, lightcolor=BORDA_CAMPO, darkcolor=BORDA_CAMPO, focuscolor=AZUL_NOITE, padding=(9, 5), font=fonte_base)
        s.map(
            "TButton",
            background=[("disabled", NEVOA), ("active", NEVOA)],
            foreground=[("disabled", TEXTO_APOIO)],
            bordercolor=[("disabled", AZUL_SUAVE)],
            lightcolor=[("disabled", AZUL_SUAVE)],
            darkcolor=[("disabled", AZUL_SUAVE)],
        )

        s.configure("Primary.TButton", background=AZUL_NOITE, foreground=BRANCO, bordercolor=AZUL_NOITE, lightcolor=AZUL_NOITE, darkcolor=AZUL_NOITE, focuscolor=SOL_CLARO, padding=(12, 5), font=fonte_bold)
        s.map(
            "Primary.TButton",
            background=[("disabled", NEVOA), ("active", GRAFITE_HOVER)],
            foreground=[("disabled", TEXTO_APOIO), ("active", BRANCO)],
            bordercolor=[("disabled", AZUL_SUAVE), ("active", GRAFITE_HOVER)],
            lightcolor=[("disabled", AZUL_SUAVE), ("active", GRAFITE_HOVER)],
            darkcolor=[("disabled", AZUL_SUAVE), ("active", GRAFITE_HOVER)],
        )

        s.configure("Danger.TButton", background=BRANCO, foreground=VERMELHO, bordercolor=VERMELHO, lightcolor=VERMELHO, darkcolor=VERMELHO, focuscolor=VERMELHO, padding=(9, 5), font=fonte_base)
        s.map(
            "Danger.TButton",
            background=[("disabled", NEVOA), ("active", VERMELHO_BG)],
            foreground=[("disabled", TEXTO_APOIO), ("active", VERMELHO)],
            bordercolor=[("disabled", AZUL_SUAVE), ("active", VERMELHO)],
            lightcolor=[("disabled", AZUL_SUAVE), ("active", VERMELHO)],
            darkcolor=[("disabled", AZUL_SUAVE), ("active", VERMELHO)],
        )

        s.configure("TNotebook", background=PEROLA, bordercolor=AZUL_SUAVE, tabmargins=(2, 2, 2, 0))
        s.configure("TNotebook.Tab", background=NEVOA, foreground=TEXTO_SEC, bordercolor=AZUL_SUAVE, padding=(16, 6), font=fonte_base)
        s.map("TNotebook.Tab", background=[("selected", BRANCO), ("active", BRANCO)], foreground=[("selected", AZUL_NOITE)], font=[("selected", fonte_bold)])

        s.configure("Treeview", background=BRANCO, fieldbackground=BRANCO, foreground=GRAFITE, bordercolor=AZUL_SUAVE, rowheight=26, font=fonte_base)
        s.configure("Treeview.Heading", background=NEVOA, foreground=GRAFITE, bordercolor=AZUL_SUAVE, relief="flat", padding=(4, 5), font=("Segoe UI", 9, "bold"))
        s.map("Treeview.Heading", background=[("active", AZUL_SUAVE)])
        s.map("Treeview", background=[("selected", AZUL_NOITE)], foreground=[("selected", BRANCO)])
        s.configure("TScrollbar", background=NEVOA, troughcolor=PEROLA, bordercolor=AZUL_SUAVE, arrowcolor=TEXTO_SEC)

    def _montar_cabecalho_marca(self) -> None:
        faixa = tk.Frame(self, bg=AZUL_NOITE, height=48)
        faixa.pack(fill="x", side="top")
        faixa.pack_propagate(False)

        esq = tk.Frame(faixa, bg=AZUL_NOITE)
        esq.pack(side="left", padx=14, pady=8)
        try:
            self._img_simbolo_macuxi = tk.PhotoImage(data=MACUXI_SIMBOLO_NEGATIVO_PNG_B64)
            tk.Label(esq, image=self._img_simbolo_macuxi, bg=AZUL_NOITE, bd=0).pack(side="left", padx=(0, 10))
        except tk.TclError:
            self._img_simbolo_macuxi = None
        self.lbl_marca_titulo = tk.Label(
            esq, text="Macuxi ERP · Simulador", bg=AZUL_NOITE, fg=BRANCO, font=("Segoe UI", 12, "bold")
        )
        self.lbl_marca_titulo.pack(side="left")
        tk.Label(
            esq, text="Banco local do cliente", bg=AZUL_NOITE, fg=TEXTO_FAIXA, font=("Segoe UI", 9)
        ).pack(side="left", padx=(10, 0), pady=(2, 0))

        dir_ = tk.Frame(faixa, bg=AZUL_NOITE)
        dir_.pack(side="right", padx=14, pady=8)
        self.lbl_modo_badge = tk.Label(dir_, text="", bg=AZUL_NOITE, fg=TEXTO_FAIXA, font=("Segoe UI", 9))
        self.lbl_modo_badge.pack(side="left", padx=(0, 12))
        tk.Label(
            dir_, text=f"v{VERSAO_SIMULADOR}", bg=GRAFITE_HOVER, fg=TEXTO_FAIXA, font=("Segoe UI", 9, "bold"), padx=8, pady=2
        ).pack(side="left")
        tk.Frame(self, bg=AZUL_SUAVE, height=1).pack(fill="x", side="top")

    # ------------------------------------------------------------------------------------------------------- Aba 1: Empresa
    def _montar_empresa(self) -> None:
        f = self.aba_empresa

        # Faixa condicional de feedback ao salvar / testar conexão na aba Empresa
        self.faixa_empresa_status = tk.Frame(f, bg=VERDE_BG, highlightbackground=VERDE, highlightthickness=1)
        self.lbl_empresa_status = tk.Label(
            self.faixa_empresa_status, text="", bg=VERDE_BG, fg=VERDE, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=4
        )
        self.lbl_empresa_status.pack(side="left", fill="x", expand=True)
        self.bt_fechar_emp_status = tk.Button(
            self.faixa_empresa_status, text="×", bg=VERDE_BG, fg=VERDE, relief="flat", font=("Segoe UI", 10, "bold"),
            command=lambda: self._mostrar_status_empresa(None), cursor="hand2", padx=8,
        )
        self.bt_fechar_emp_status.pack(side="right")

        self.colunas_emp = ttk.Frame(f)
        self.colunas_emp.pack(fill="x", anchor="n")
        self.colunas_emp.columnconfigure(0, weight=1, uniform="emp")
        self.colunas_emp.columnconfigure(1, weight=1, uniform="emp")

        esq = ttk.LabelFrame(self.colunas_emp, text="Empresa simulada", padding=12)
        esq.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        esq.columnconfigure(1, weight=1)

        dir_ = ttk.LabelFrame(self.colunas_emp, text="Integração", padding=12)
        dir_.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        dir_.columnconfigure(1, weight=1)

        self.vars: dict[str, tk.StringVar] = {}
        self._campo(esq, 0, "razao_social", "Razão social")
        self._campo(esq, 1, "nome_fantasia", "Nome fantasia")

        ttk.Label(esq, text="CNPJ", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 10))
        linha_cnpj = ttk.Frame(esq, style="Card.TFrame")
        linha_cnpj.grid(row=2, column=1, sticky="ew", pady=4)
        linha_cnpj.columnconfigure(0, weight=3)
        linha_cnpj.columnconfigure(2, weight=2)
        self.vars["cnpj"] = tk.StringVar(value=str(self.empresa.cnpj))
        ttk.Entry(linha_cnpj, textvariable=self.vars["cnpj"]).grid(row=0, column=0, sticky="ew")
        ttk.Label(linha_cnpj, text="Subdomínio", style="Card.TLabel").grid(row=0, column=1, sticky="w", padx=(12, 6))
        self.vars["subdominio_empresa"] = tk.StringVar(value=str(self.empresa.subdominio_empresa))
        ent_sub = ttk.Entry(linha_cnpj, textvariable=self.vars["subdominio_empresa"], width=14)
        ent_sub.grid(row=0, column=2, sticky="ew")
        ent_sub.bind("<KeyRelease>", lambda _e: self._atualizar_cabecalhos_modo())

        ttk.Label(esq, text="Cidade", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=4, padx=(0, 10))
        linha_cid = ttk.Frame(esq, style="Card.TFrame")
        linha_cid.grid(row=3, column=1, sticky="ew", pady=4)
        linha_cid.columnconfigure(0, weight=1)
        self.vars["cidade"] = tk.StringVar(value=str(self.empresa.cidade))
        ttk.Entry(linha_cid, textvariable=self.vars["cidade"]).grid(row=0, column=0, sticky="ew")
        ttk.Label(linha_cid, text="UF", style="Card.TLabel").grid(row=0, column=1, sticky="w", padx=(12, 6))
        self.vars["uf"] = tk.StringVar(value=str(self.empresa.uf))
        ttk.Entry(linha_cid, textvariable=self.vars["uf"], width=5).grid(row=0, column=2, sticky="w")

        ttk.Label(esq, text="Domínio", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=(6, 4), padx=(0, 10))
        self.lbl_dominio_emp = ttk.Label(
            esq, text="", background=BRANCO, foreground=AZUL_NOITE, font=("Consolas", 9, "bold")
        )
        self.lbl_dominio_emp.grid(row=4, column=1, sticky="w", pady=(6, 4))

        ttk.Label(esq, text="Pasta dos CSV", style="Card.TLabel").grid(row=5, column=0, sticky="w", pady=4, padx=(0, 10))
        self.vars["pasta_mockup"] = tk.StringVar(value=str(self.empresa.pasta_mockup))
        ttk.Entry(esq, textvariable=self.vars["pasta_mockup"]).grid(row=5, column=1, sticky="ew", pady=4)

        # Integração
        self._campo(dir_, 0, "erp_url", "Endereço do ERP")
        self.vars["erp_url"].trace_add("write", lambda *_a: self._atualizar_cabecalhos_modo())

        ttk.Label(dir_, text="Conector", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 10))
        linha_con = ttk.Frame(dir_, style="Card.TFrame")
        linha_con.grid(row=1, column=1, sticky="ew", pady=4)
        linha_con.columnconfigure(0, weight=1)
        self.vars["conector_id"] = tk.StringVar(value=str(self.empresa.conector_id))
        ttk.Entry(linha_con, textvariable=self.vars["conector_id"], width=16).grid(row=0, column=0, sticky="ew")
        self.var_envio_auto = tk.BooleanVar(value=bool(self.empresa.envio_automatico))
        ttk.Checkbutton(
            linha_con, text="Auto a cada", variable=self.var_envio_auto, style="Card.TCheckbutton"
        ).grid(row=0, column=1, sticky="w", padx=(12, 4))
        self.vars["intervalo_min"] = tk.StringVar(value=str(self.empresa.intervalo_min))
        ttk.Entry(linha_con, textvariable=self.vars["intervalo_min"], width=4).grid(row=0, column=2, sticky="w")
        ttk.Label(linha_con, text="min", style="Card.TLabel").grid(row=0, column=3, sticky="w", padx=(4, 0))

        ttk.Label(dir_, text="Modo da API", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 10))
        quadro_modo = ttk.Frame(dir_, style="Card.TFrame")
        quadro_modo.grid(row=2, column=1, sticky="ew", pady=4)
        self.var_modo_api = tk.StringVar(value=self.empresa.modo_api)
        ttk.Radiobutton(
            quadro_modo, text="API REST (/v1)", value=config.MODO_REST_V1, variable=self.var_modo_api,
            style="Card.TRadiobutton", command=self._atualizar_cabecalhos_modo,
        ).pack(side="left", padx=(0, 16))
        ttk.Radiobutton(
            quadro_modo, text="Legado (/v1/entrada)", value=config.MODO_ENTRADA_LEGADO, variable=self.var_modo_api,
            style="Card.TRadiobutton", command=self._atualizar_cabecalhos_modo,
        ).pack(side="left")

        self._campo(dir_, 3, "pasta_bap_central", "Pasta de carga externa")
        self._campo(dir_, 4, "repo_bap_central", "Repositório de carga")

        ttk.Label(dir_, text="Chave da API", style="Card.TLabel").grid(row=5, column=0, sticky="w", pady=4, padx=(0, 10))
        linha_chave = ttk.Frame(dir_, style="Card.TFrame")
        linha_chave.grid(row=5, column=1, sticky="ew", pady=4)
        linha_chave.columnconfigure(0, weight=1)
        self.var_chave = tk.StringVar()
        ttk.Entry(linha_chave, textvariable=self.var_chave, show="•").grid(row=0, column=0, sticky="ew")
        self.lbl_chave = ttk.Label(
            linha_chave, text="", background=BRANCO, foreground=VERDE, font=("Consolas", 9, "bold")
        )
        self.lbl_chave.grid(row=0, column=1, sticky="e", padx=(10, 0))
        ttk.Label(
            dir_, text="Deixe em branco para manter a chave salva.", style="CardApoio.TLabel"
        ).grid(row=6, column=1, sticky="w", pady=(0, 2))
        self._atualizar_rotulo_chave()

        # Bloco full-width 1: Links do ambiente em linha única (sem repetir https:// nem a URL do ERP)
        links_box = ttk.LabelFrame(f, text="Links do ambiente", padding=(12, 8))
        links_box.pack(fill="x", pady=(10, 0))
        for col_i in range(4):
            links_box.columnconfigure(col_i, weight=1, uniform="links_row")
        self.lbl_links_ambiente: dict[str, ttk.Label] = {}
        self._urls_links_ambiente: dict[str, str] = {}
        for idx_l, (chave_l, rot_l) in enumerate([
            ("erp", "Macuxi ERP"),
            ("fdv", "Macuxi FDV"),
            ("biblioteca", "Biblioteca"),
            ("mail", "Webmail"),
        ]):
            cel = ttk.Frame(links_box, style="Card.TFrame")
            cel.grid(row=0, column=idx_l, sticky="w", padx=(0, 12))
            lbl_url = ttk.Label(
                cel, text=f"{rot_l} ↗", background=BRANCO, foreground=AZUL_NOITE,
                cursor="hand2", font=("Segoe UI", 10, "bold", "underline"),
            )
            lbl_url.pack(anchor="w")
            lbl_url.bind("<Button-1>", lambda _e, cl=chave_l: self._abrir_link_ambiente(cl))
            self.lbl_links_ambiente[chave_l] = lbl_url

        # Bloco full-width 2: Resumo da base local (elimina espaço morto e apoia troca de servidor)
        resumo_box = ttk.LabelFrame(f, text="Base local e sincronização", padding=(12, 10))
        resumo_box.pack(fill="both", expand=True, pady=(10, 0))
        resumo_box.columnconfigure(0, weight=1)
        resumo_box.columnconfigure(1, weight=1)

        grade_cad = ttk.Frame(resumo_box, style="Card.TFrame")
        grade_cad.grid(row=0, column=0, columnspan=2, sticky="ew")
        for col_c in range(4):
            grade_cad.columnconfigure(col_c, weight=1, uniform="cad_kpi")
        self._lbl_cont_cad: dict[str, ttk.Label] = {}
        for idx_c, cad in enumerate(k.ORDEM):
            r_c, c_c = divmod(idx_c, 4)
            bloco = ttk.Frame(grade_cad, style="Card.TFrame")
            bloco.grid(row=r_c, column=c_c, sticky="w", padx=(0, 16), pady=3)
            ttk.Label(bloco, text=f"{k.ROTULOS[cad]}:", style="CardApoio.TLabel").pack(side="left", padx=(0, 6))
            lbl_v = ttk.Label(bloco, text="0", background=BRANCO, foreground=GRAFITE, font=("Segoe UI", 10, "bold"))
            lbl_v.pack(side="left")
            self._lbl_cont_cad[cad] = lbl_v

        ttk.Separator(resumo_box, orient="horizontal").grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 8))
        self.lbl_resumo_sinc = ttk.Label(resumo_box, text="", style="Card.TLabel")
        self.lbl_resumo_sinc.grid(row=2, column=0, columnspan=2, sticky="w")
        self._atualizar_resumo_base_local()

        # Rodapé único da aba Empresa (principal à esquerda; secundários e destrutivos à direita)
        rodape = ttk.Frame(f)
        rodape.pack(fill="x", pady=(10, 0))
        ttk.Button(rodape, text="Salvar configurações", style="Primary.TButton", command=self._salvar_empresa).pack(side="left")
        self.bt_testar_emp = ttk.Button(rodape, text="Testar conexão", command=self._testar_conexao_empresa)
        self.bt_testar_emp.pack(side="left", padx=(6, 0))
        ttk.Button(rodape, text="Limpar chave", style="Danger.TButton", command=self._limpar_chave).pack(side="right")
        self.bt_reiniciar_sinc = ttk.Button(
            rodape, text="Reiniciar sincronização", style="Danger.TButton", command=self._reiniciar_sincronizacao
        )
        self.bt_reiniciar_sinc.pack(side="right", padx=(0, 6))
        ttk.Button(rodape, text="Pasta de carga…", command=self._escolher_pasta_bap_central).pack(side="right", padx=(0, 6))
        ttk.Button(rodape, text="Pasta dos CSV…", command=self._escolher_pasta).pack(side="right", padx=(0, 6))

    def _mostrar_status_empresa(self, texto: str | None, nivel: str = "ok") -> None:
        if not texto:
            if self.faixa_empresa_status.winfo_manager() == "pack":
                self.faixa_empresa_status.pack_forget()
            return
        bg, fg, icone = {
            "ok": (VERDE_BG, VERDE, "●"),
            "aviso": (AMBAR_BG, AMBAR, "⚠"),
            "erro": (VERMELHO_BG, VERMELHO, "✖"),
        }.get(nivel, (VERDE_BG, VERDE, "●"))
        self.faixa_empresa_status.config(bg=bg, highlightbackground=fg)
        self.lbl_empresa_status.config(text=f"{icone} {texto}", bg=bg, fg=fg)
        self.bt_fechar_emp_status.config(bg=bg, fg=fg)
        if self.faixa_empresa_status.winfo_manager() != "pack":
            self.faixa_empresa_status.pack(fill="x", pady=(0, 8), before=self.colunas_emp)

    def _atualizar_rotulo_chave(self) -> None:
        chave = config.ler_chave(self.empresa.conector_id)
        if chave:
            self.lbl_chave.config(text=f"Salva: {config.prefixo(chave)}", foreground=VERDE)
        else:
            self.lbl_chave.config(text="Sem chave", foreground=AMBAR)

    def _atualizar_resumo_base_local(self) -> None:
        if not hasattr(self, "_lbl_cont_cad"):
            return
        for cad, lbl in self._lbl_cont_cad.items():
            lbl.config(text=_fmt_int(self.banco.contar(cad)))
        if self.banco.tem_estado_sincronizacao():
            self.lbl_resumo_sinc.config(
                text="Estado: há retornos ou lotes de sincronização anterior (reinicie ao trocar de servidor).",
                foreground=AMBAR,
            )
        else:
            self.lbl_resumo_sinc.config(
                text="Estado: limpo para sincronizar do zero com o servidor atual.",
                foreground=VERDE,
            )

    def _abrir_link_ambiente(self, chave: str) -> None:
        erp_url = self.vars["erp_url"].get().strip() if hasattr(self, "vars") and "erp_url" in self.vars else self.empresa.erp_url
        url = config.links_ambiente(erp_url).get(chave)
        if url:
            webbrowser.open(url)

    def _texto_chave_guardada(self) -> str:
        return config.prefixo(config.ler_chave(self.empresa.conector_id))

    def _campo(self, f, linha: int, nome: str, rotulo: str) -> None:
        ttk.Label(f, text=rotulo, style="Card.TLabel").grid(row=linha, column=0, sticky="w", pady=4, padx=(0, 10))
        v = tk.StringVar(value=str(getattr(self.empresa, nome)))
        self.vars[nome] = v
        ttk.Entry(f, textvariable=v).grid(row=linha, column=1, sticky="ew", pady=4)

    def _atualizar_cabecalhos_modo(self) -> None:
        modo = self.var_modo_api.get() if hasattr(self, "var_modo_api") else self.empresa.modo_api
        rot_modo = "API REST (/v1)" if modo == config.MODO_REST_V1 else "Legado (/v1/entrada)"
        conector = self.vars["conector_id"].get().strip() if hasattr(self, "vars") and "conector_id" in self.vars else self.empresa.conector_id
        erp_url = self.vars["erp_url"].get().strip() if hasattr(self, "vars") and "erp_url" in self.vars else self.empresa.erp_url
        subdom = self.vars["subdominio_empresa"].get().strip() if hasattr(self, "vars") and "subdominio_empresa" in self.vars else self.empresa.subdominio_empresa
        host = config.host_erp(erp_url)
        if hasattr(self, "lbl_dominio_emp"):
            self.lbl_dominio_emp.config(text=f"@{config.dominio_empresa(subdom, erp_url)}")
        if hasattr(self, "_urls_links_ambiente"):
            self._urls_links_ambiente = config.links_ambiente(erp_url)
        if hasattr(self, "lbl_modo_badge"):
            self.lbl_modo_badge.config(text=f"{host}  ·  {rot_modo}  ·  Conector: {conector or self.empresa.conector_id}")

    def _salvar_empresa(self) -> None:
        url_anterior = self.empresa.erp_url
        conector_anterior = self.empresa.conector_id
        chave_nova = self.var_chave.get().strip()
        for nome, v in self.vars.items():
            valor = v.get().strip()
            if nome == "intervalo_min":
                setattr(self.empresa, nome, max(1, int(valor or 15)))
            elif nome == "subdominio_empresa":
                slug = config.normalizar_subdominio(valor)
                setattr(self.empresa, nome, slug)
                v.set(slug)
            else:
                setattr(self.empresa, nome, valor)
        self.empresa.modo_api = self.var_modo_api.get() or config.MODO_REST_V1
        self.empresa.envio_automatico = bool(self.var_envio_auto.get())
        if not k.cnpj_valido(self.empresa.cnpj):
            messagebox.showwarning("CNPJ", "O CNPJ da empresa simulada está com dígito inválido (só aviso; a empresa foi salva).")
        config.salvar(self.empresa)
        if chave_nova:
            no_cofre = config.gravar_chave(self.empresa.conector_id, chave_nova)
            self.var_chave.set("")
            if not no_cofre:
                messagebox.showinfo("Chave", "O cofre do sistema não respondeu: a chave vale só até fechar o programa.")
        self._atualizar_rotulo_chave()
        self._atualizar_cabecalhos_modo()
        self._aplicar_config_auto()
        self._atualizar_resumo_base_local()
        self._mostrar_status_empresa("Configurações salvas.", nivel="ok")
        self._log(
            f"Configurações salvas (subdomínio {self.empresa.subdominio_empresa} · modo {self.empresa.modo_api} · auto "
            f"{'ligado ' + str(self.empresa.intervalo_min) + 'm' if self.empresa.envio_automatico else 'desligado'})."
        )
        trocou_destino = bool(
            chave_nova
            or self.empresa.erp_url != url_anterior
            or self.empresa.conector_id != conector_anterior
        )
        if trocou_destino and self.banco.tem_estado_sincronizacao():
            if messagebox.askyesno(
                "Reiniciar sincronização?",
                "Há dados de sincronizações anteriores neste computador.\n\n"
                "Se você trocou de servidor ou de base, deseja reiniciar a sincronização agora? "
                "Os 8 cadastros locais continuam intactos.",
            ):
                self._executar_reinicio_sincronizacao()

    def _testar_conexao_empresa(self) -> None:
        erp_url = self.vars["erp_url"].get().strip() or self.empresa.erp_url
        conector = self.vars["conector_id"].get().strip() or self.empresa.conector_id
        chave = self.var_chave.get().strip() or config.ler_chave(conector)
        cli = ClienteApi(erp_url, conector, chave, modo_api=self.var_modo_api.get() or self.empresa.modo_api)
        self._mostrar_status_empresa("Verificando servidor…", nivel="aviso")

        def rodar() -> None:
            try:
                r_saude = cli.consultar_saude()
                info = resumir_saude(r_saude)
                self.fila.put(("saude", info))
                self.fila.put(("status_empresa", (str(info["resumo"]), str(info["nivel"]))))
                if info["nivel"] == "erro":
                    self.fila.put(("log_erro", f"Saúde do servidor: {info['resumo']}"))
                else:
                    self.fila.put(f"Saúde do servidor: {info['resumo']}")
                if chave and info["nivel"] == "ok":
                    r_sinal = cli.sinal()
                    if r_sinal.status == 200:
                        self.fila.put(("sinal", (True, "Conectado")))
                        self.fila.put(("status_empresa", (f"{info['resumo']} · Chave autenticada", "ok")))
                    else:
                        msg = explicar(r_sinal, endpoint=f"POST {cli.prefixo}/sinal")
                        self.fila.put(("status_empresa", (f"{info['resumo']} · Chave recusada ({r_sinal.status})", "erro")))
                        self.fila.put(("log_erro", f"Teste de chave: {msg}"))
            except ErroRede as e:
                self.fila.put(("saude", {"nivel": "erro", "resumo": str(e)}))
                self.fila.put(("status_empresa", (str(e), "erro")))
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _reiniciar_sincronizacao(self) -> None:
        if self.rodando:
            messagebox.showwarning("Em andamento", "Pare a sincronização antes de reiniciar o estado local.")
            return
        if not messagebox.askyesno(
            "Reiniciar sincronização",
            "Limpar lotes pendentes e retornos recebidos do ERP "
            "(pedidos, pré-cadastros, notas fiscais e títulos) para sincronizar do zero?\n\n"
            "Os 8 cadastros locais continuam intactos.",
        ):
            return
        self._executar_reinicio_sincronizacao()

    def _executar_reinicio_sincronizacao(self) -> None:
        removidos = self.banco.reiniciar_sincronizacao(limpar_historico=False)
        total = sum(removidos.values())
        self._limpar_resultados_endpoints()
        if self._modo_painel_dir == "dados":
            self._listar_dados()
        self._atualizar_resumo_base_local()
        self._mostrar_status_empresa(
            f"Sincronização reiniciada ({_fmt_int(total)} registro(s) limpo(s); 8 cadastros locais mantidos).",
            nivel="ok",
        )
        self._log(
            f"Sincronização reiniciada ({total} registro(s) limpo(s); 8 cadastros locais mantidos)."
        )

    def _aplicar_config_auto(self) -> None:
        if self._after_auto_id is not None:
            try:
                self.after_cancel(self._after_auto_id)
            except tk.TclError:
                pass
            self._after_auto_id = None
        self.automatico = bool(self.empresa.envio_automatico)
        self._atualizar_estado_execucao()
        if self.automatico and not os.environ.get("PYTEST_CURRENT_TEST"):
            self._agendar_proximo_envio_auto()

    def _agendar_proximo_envio_auto(self) -> None:
        if not self.automatico:
            return
        self._after_auto_id = self.after(max(1, int(self.empresa.intervalo_min)) * 60_000, self._tique)

    def _tique(self) -> None:
        self._after_auto_id = None
        if not self.automatico:
            return
        self._enviar(confirmar=False)
        self._agendar_proximo_envio_auto()

    def _limpar_chave(self) -> None:
        if messagebox.askyesno("Limpar chave", f"Remover a chave guardada para o conector '{self.empresa.conector_id}'?"):
            config.remover_chave(self.empresa.conector_id)
            self.var_chave.set("")
            self._atualizar_rotulo_chave()
            self._mostrar_status_empresa("Chave removida do cofre.", nivel="aviso")
            self._log("Chave removida do cofre.")

    def _escolher_pasta(self) -> None:
        p = filedialog.askdirectory(title="Pasta com os CSV (mockup-data)")
        if p:
            self.vars["pasta_mockup"].set(p)

    def _escolher_pasta_bap_central(self) -> None:
        p = filedialog.askdirectory(title="Pasta de carga externa (com RELATORIOS/DADOS)")
        if p:
            self.vars["pasta_bap_central"].set(p)

    # ------------------------------------------------------------------------------------------------------- Aba 2: Endpoints (Unificada)
    def _rotulo_combo_ep_recurso(self, rec: str) -> str:
        if rec == "todos":
            return "Todos"
        qtd = sum(1 for e in ep.CATALOGO_ENDPOINTS_REST if e.recurso == rec)
        rot = ep.ROTULOS_GRUPOS_ENDPOINTS.get(rec, rec)
        return f"{rot} ({qtd})"

    def _recurso_combo_ep(self) -> str:
        val = self.var_ep_recurso.get() if hasattr(self, "var_ep_recurso") else ""
        if not val or val.startswith("Todos"):
            return "todos"
        for rec in ep.GRUPOS_ENDPOINTS:
            if val == rec or val == self._rotulo_combo_ep_recurso(rec):
                return rec
        return "todos"

    def _largura_coluna_dados(self, col: str) -> int:
        if col in ("ativo", "uf"):
            return 56
        if col in ("serie", "parcela", "total_parcelas", "crt", "unidade", "conta_como_real"):
            return 78
        if col == "sku":
            return 145
        if col in ("codigo", "ncm", "cest", "status", "ambiente"):
            return 110
        if col in k.COLUNAS_DATA_HORA:
            return 172
        if col == "external_id":
            return 190
        if col in ("documento", "cnpj", "cpf", "numero", "numero_erp", "telefone"):
            return 146
        if any(p in col for p in ("razao_social", "nome", "descricao", "endereco", "logradouro", "arvore_catalogo", "observacao", "chave")):
            return 220
        return 135

    def _montar_endpoints(self) -> None:
        f = self.aba_endpoints

        # Linha 1: Filtros do catálogo
        filtros = ttk.Frame(f)
        filtros.pack(fill="x", pady=(0, 6))
        ttk.Label(filtros, text="Recurso:").pack(side="left")
        opcoes_rec = [self._rotulo_combo_ep_recurso("todos")] + [
            self._rotulo_combo_ep_recurso(r) for r in ep.GRUPOS_ENDPOINTS
        ]
        self.var_ep_recurso = tk.StringVar(value=opcoes_rec[0])
        cb_rec = ttk.Combobox(filtros, textvariable=self.var_ep_recurso, values=opcoes_rec, state="readonly", width=24)
        cb_rec.pack(side="left", padx=6)
        cb_rec.bind("<<ComboboxSelected>>", lambda _e: self._listar_endpoints())

        ttk.Label(filtros, text="Método:").pack(side="left", padx=(6, 0))
        self.var_ep_metodo = tk.StringVar(value="Todos")
        cb_met = ttk.Combobox(
            filtros, textvariable=self.var_ep_metodo, values=["Todos", "GET", "POST", "PATCH", "PUT", "DELETE"],
            state="readonly", width=9,
        )
        cb_met.pack(side="left", padx=6)
        cb_met.bind("<<ComboboxSelected>>", lambda _e: self._listar_endpoints())

        ttk.Label(filtros, text="Buscar:").pack(side="left", padx=(6, 0))
        self.var_ep_busca = tk.StringVar()
        ent_ep = ttk.Entry(filtros, textvariable=self.var_ep_busca, width=26)
        ent_ep.pack(side="left", padx=6, fill="x", expand=True)
        ent_ep.bind("<KeyRelease>", lambda _e: self._listar_endpoints())
        self.lbl_ep_cont = ttk.Label(filtros, text="", style="Sec.TLabel")
        self.lbl_ep_cont.pack(side="right", padx=(8, 0))

        # Faixa condicional âmbar (só quando Carga completa marcada)
        self.faixa_aviso_completa = tk.Frame(f, bg=AMBAR_BG, highlightbackground=AMBAR, highlightthickness=1)
        tk.Label(
            self.faixa_aviso_completa,
            text="⚠ Carga completa ativa: registros fora desta carga serão inativados no ERP (sujeito à trava de 30%).",
            bg=AMBAR_BG, fg=AMBAR, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=4,
        ).pack(fill="x")

        # Faixa condicional vermelha de HTTP 403 (só quando existir bloqueio na sessão)
        self.faixa_403 = tk.Frame(f, bg=VERMELHO_BG, highlightbackground=VERMELHO, highlightthickness=1)
        self.lbl_403_resumo = tk.Label(
            self.faixa_403, text="", bg=VERMELHO_BG, fg=VERMELHO, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=4
        )
        self.lbl_403_resumo.pack(side="left", fill="x", expand=True)
        tk.Button(
            self.faixa_403, text="×", bg=VERMELHO_BG, fg=VERMELHO, relief="flat", font=("Segoe UI", 10, "bold"),
            command=lambda: self._mostrar_erro_403(None), cursor="hand2", padx=8,
        ).pack(side="right")

        # Faixa condicional de diagnóstico do servidor (exibida ao rodar Testar tudo / Testar conexão)
        self.faixa_saude = tk.Frame(f, bg=VERDE_BG, highlightbackground=VERDE, highlightthickness=1)
        self.lbl_saude_resumo = tk.Label(
            self.faixa_saude, text="", bg=VERDE_BG, fg=VERDE, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=4
        )
        self.lbl_saude_resumo.pack(side="left", fill="x", expand=True)
        self.bt_fechar_saude = tk.Button(
            self.faixa_saude, text="×", bg=VERDE_BG, fg=VERDE, relief="flat", font=("Segoe UI", 10, "bold"),
            command=lambda: self._mostrar_saude_servidor(None), cursor="hand2", padx=8,
        )
        self.bt_fechar_saude.pack(side="right")

        # Corpo dividido horizontalmente (40% Catálogo | 60% Painel contextual — UX-2)
        self.corpo_ep = ttk.Frame(f)
        self.corpo_ep.pack(fill="both", expand=True)
        self.corpo_ep.columnconfigure(0, weight=40, uniform="ep_split")
        self.corpo_ep.columnconfigure(1, weight=60, uniform="ep_split")
        self.corpo_ep.rowconfigure(0, weight=1)

        esq = ttk.LabelFrame(self.corpo_ep, text="Catálogo", padding=8)
        esq.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        esq.rowconfigure(0, weight=1)
        esq.columnconfigure(0, weight=1)

        cols_ep = ("metodo", "caminho", "http", "status")
        self.grade_ep = ttk.Treeview(esq, columns=cols_ep, show="headings", selectmode="browse")
        for col, tit, larg, minw, anc in [
            ("metodo", "Método", 68, 64, "center"),
            ("caminho", "Endpoint", 210, 140, "w"),
            ("http", "HTTP", 50, 46, "center"),
            ("status", "Status", 94, 86, "w"),
        ]:
            self.grade_ep.heading(col, text=tit)
            self.grade_ep.column(col, width=larg, minwidth=minw, anchor=anc, stretch=(col == "caminho"))
        self.grade_ep.tag_configure("ok", foreground=VERDE)
        self.grade_ep.tag_configure("erro", foreground=VERMELHO)
        self.grade_ep.tag_configure("alerta", foreground=AMBAR)
        sy_ep = ttk.Scrollbar(esq, orient="vertical", command=self.grade_ep.yview)
        self.grade_ep.configure(yscrollcommand=sy_ep.set)
        self.grade_ep.grid(row=0, column=0, sticky="nsew")
        sy_ep.grid(row=0, column=1, sticky="ns")
        self.grade_ep.bind("<<TreeviewSelect>>", lambda _e: self._ao_selecionar_endpoint())

        # Painel direito contextual (alterna entre Dados e JSON)
        self.painel_dir = ttk.LabelFrame(self.corpo_ep, text="Dados", padding=8)
        self.painel_dir.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.painel_dir.rowconfigure(0, weight=1)
        self.painel_dir.columnconfigure(0, weight=1)

        # --- Subpainel A: Dados do recurso selecionado ---
        self.frame_dados = ttk.Frame(self.painel_dir, style="Card.TFrame")
        self.frame_dados.rowconfigure(1, weight=1)
        self.frame_dados.columnconfigure(0, weight=1)

        self.topo_d = ttk.Frame(self.frame_dados, style="Card.TFrame")
        self.topo_d.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(self.topo_d, text="Filtrar:", style="Card.TLabel").pack(side="left")
        self.var_busca_dados = tk.StringVar()
        ent_bd = ttk.Entry(self.topo_d, textvariable=self.var_busca_dados, width=26)
        ent_bd.pack(side="left", padx=(6, 0), fill="x", expand=True)
        ent_bd.bind("<Return>", lambda _e: self._listar_dados())
        ent_bd.bind("<KeyRelease>", lambda _e: self._listar_dados())
        self.lbl_dados_info = ttk.Label(self.topo_d, text="", style="CardApoio.TLabel")

        wrap_d = ttk.Frame(self.frame_dados, style="Card.TFrame")
        wrap_d.grid(row=1, column=0, sticky="nsew")
        wrap_d.rowconfigure(0, weight=1)
        wrap_d.columnconfigure(0, weight=1)
        self.grade_dados = ttk.Treeview(wrap_d, show="headings", selectmode="browse")
        syd = ttk.Scrollbar(wrap_d, orient="vertical", command=self.grade_dados.yview)
        sxd = ttk.Scrollbar(wrap_d, orient="horizontal", command=self.grade_dados.xview)
        self.grade_dados.configure(yscrollcommand=syd.set, xscrollcommand=sxd.set)
        self.grade_dados.grid(row=0, column=0, sticky="nsew")
        syd.grid(row=0, column=1, sticky="ns")
        sxd.grid(row=1, column=0, sticky="ew")
        self.grade_dados.bind("<Double-1>", lambda _e: self._editar_dado())

        # --- Subpainel B: JSON do endpoint selecionado (sem título repetido e sem borda preta) ---
        self.frame_json = ttk.Frame(self.painel_dir, style="Card.TFrame")
        self.frame_json.columnconfigure(1, weight=1)
        self.frame_json.rowconfigure(4, weight=0)
        self.frame_json.rowconfigure(6, weight=1)

        self.lbl_ep_meta = ttk.Label(self.frame_json, text="", style="CardApoio.TLabel", wraplength=560, justify="left")
        self.lbl_ep_meta.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

        self.linha_ep_params = ttk.Frame(self.frame_json, style="Card.TFrame")
        self.linha_ep_params.grid(row=1, column=0, columnspan=2, sticky="ew", pady=2)
        self.linha_ep_params.columnconfigure(1, weight=1)
        self.linha_ep_params.columnconfigure(3, weight=1)
        self.lbl_ep_p1 = ttk.Label(self.linha_ep_params, text="{id}:", style="Card.TLabel")
        self.lbl_ep_p1.grid(row=0, column=0, sticky="w", padx=(0, 6))
        self.var_ep_param1 = tk.StringVar()
        self.ent_ep_param1 = ttk.Entry(self.linha_ep_params, textvariable=self.var_ep_param1)
        self.ent_ep_param1.grid(row=0, column=1, sticky="ew")
        self.ent_ep_param1.bind("<KeyRelease>", lambda _e: self._atualizar_url_endpoint())

        self.lbl_ep_p2 = ttk.Label(self.linha_ep_params, text="{id2}:", style="Card.TLabel")
        self.lbl_ep_p2.grid(row=0, column=2, sticky="w", padx=(12, 6))
        self.var_ep_param2 = tk.StringVar()
        self.ent_ep_param2 = ttk.Entry(self.linha_ep_params, textvariable=self.var_ep_param2)
        self.ent_ep_param2.grid(row=0, column=3, sticky="ew")
        self.ent_ep_param2.bind("<KeyRelease>", lambda _e: self._atualizar_url_endpoint())

        ttk.Label(self.frame_json, text="Query:", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=3, padx=(0, 8))
        self.var_ep_query = tk.StringVar()
        self.ent_ep_query = ttk.Entry(self.frame_json, textvariable=self.var_ep_query)
        self.ent_ep_query.grid(row=2, column=1, sticky="ew", pady=3)
        self.ent_ep_query.bind("<KeyRelease>", lambda _e: self._atualizar_url_endpoint())

        ttk.Label(self.frame_json, text="URL final:", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=3, padx=(0, 8))
        self.lbl_ep_url = ttk.Label(
            self.frame_json, text="", background=BRANCO, foreground=AZUL_NOITE, font=("Consolas", 9), wraplength=540
        )
        self.lbl_ep_url.grid(row=3, column=1, sticky="w", pady=3)

        self.q_ep_req = ttk.Frame(self.frame_json, style="Card.TFrame")
        self.q_ep_req.grid(row=4, column=0, columnspan=2, sticky="nsew", pady=(6, 4))
        self.q_ep_req.rowconfigure(1, weight=1)
        self.q_ep_req.columnconfigure(0, weight=1)
        ttk.Label(self.q_ep_req, text="Corpo JSON:", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 2))
        self.txt_ep_corpo = tk.Text(
            self.q_ep_req, height=6, wrap="word", font=("Consolas", 9),
            bg=BRANCO, fg=GRAFITE, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=BORDA_CAMPO, highlightcolor=AZUL_NOITE, padx=6, pady=4,
        )
        s_req = ttk.Scrollbar(self.q_ep_req, orient="vertical", command=self.txt_ep_corpo.yview)
        self.txt_ep_corpo.configure(yscrollcommand=s_req.set)
        self.txt_ep_corpo.grid(row=1, column=0, sticky="nsew")
        s_req.grid(row=1, column=1, sticky="ns")

        self.lbl_ep_resp_status = ttk.Label(self.frame_json, text="Resposta:", style="CardApoio.TLabel")
        self.lbl_ep_resp_status.grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 2))

        q_resp = ttk.Frame(self.frame_json, style="Card.TFrame")
        q_resp.grid(row=6, column=0, columnspan=2, sticky="nsew")
        q_resp.rowconfigure(0, weight=1)
        q_resp.columnconfigure(0, weight=1)
        self.txt_ep_resp = tk.Text(
            q_resp, height=8, wrap="word", state="disabled", font=("Consolas", 9),
            bg=BRANCO, fg=GRAFITE, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=BORDA_CAMPO, highlightcolor=AZUL_NOITE, padx=6, pady=4,
        )
        s_resp = ttk.Scrollbar(q_resp, orient="vertical", command=self.txt_ep_resp.yview)
        self.txt_ep_resp.configure(yscrollcommand=s_resp.set)
        self.txt_ep_resp.grid(row=0, column=0, sticky="nsew")
        s_resp.grid(row=0, column=1, sticky="ns")

        # Opções de envio imediatamente acima do rodapé (proximidade semântica com Enviar — UX-4)
        opcoes = ttk.Frame(f)
        opcoes.pack(fill="x", pady=(6, 0))
        self.var_zerar_bap = tk.BooleanVar(value=False)
        self.chk_zerar_bap = ttk.Checkbutton(opcoes, text="Zerar banco local", variable=self.var_zerar_bap)
        self.chk_zerar_bap.pack(side="left")

        self.var_carga_completa_bap = tk.BooleanVar(value=False)
        self.chk_carga_completa_bap = ttk.Checkbutton(
            opcoes, text="Carga completa",
            variable=self.var_carga_completa_bap, command=self._ao_alternar_carga_completa,
        )
        self.chk_carga_completa_bap.pack(side="left", padx=(18, 0))

        self.lbl_estado = ttk.Label(opcoes, text="", style="Sec.TLabel")
        self.lbl_estado.pack(side="right")

        # Rodapé único da aba Endpoints (5 botões enxutos + Executar contextual só no modo JSON)
        self.rodape_ep = ttk.Frame(f)
        self.rodape_ep.pack(fill="x", pady=(6, 0))
        self.bt_enviar = ttk.Button(self.rodape_ep, text="Enviar", style="Primary.TButton", command=self._enviar)
        self.bt_enviar.pack(side="left")
        self.bt_receber = ttk.Button(self.rodape_ep, text="Receber", command=self._receber)
        self.bt_receber.pack(side="left", padx=(6, 0))
        self.bt_testar = ttk.Button(self.rodape_ep, text="Testar tudo", command=self._testar_tudo)
        self.bt_testar.pack(side="left", padx=(6, 0))
        self.bt_acoes = ttk.Button(self.rodape_ep, text="Ações ▾", command=self._abrir_menu_acoes)
        self.bt_acoes.pack(side="left", padx=(6, 0))
        self.bt_exec_ep = ttk.Button(self.rodape_ep, text="Executar endpoint", command=self._executar_endpoint_selecionado)
        self.bt_parar = ttk.Button(self.rodape_ep, text="Parar", style="Danger.TButton", command=self._parar)
        self.bt_parar.pack(side="right")

        self._menu_acoes = tk.Menu(self, tearoff=False, bg=BRANCO, fg=GRAFITE, activebackground=AZUL_NOITE, activeforeground=BRANCO)

        self._listar_endpoints()

    def _recurso_dados_atual(self) -> tuple[str | None, str | None]:
        spec = self._endpoint_atual
        if not spec:
            return None, None
        if spec.recurso in REC_PARA_CAD:
            return "local", REC_PARA_CAD[spec.recurso]
        if spec.recurso in REC_PARA_RETORNO:
            return "retorno", REC_PARA_RETORNO[spec.recurso]
        return None, None

    def _alternar_painel_dir(self, modo: str, explicito: bool = True) -> None:
        if explicito:
            self._preferencia_painel_dir = modo
        tipo, _ = self._recurso_dados_atual()
        efetivo = "json" if (modo == "dados" and tipo is None) else modo
        self._modo_painel_dir = efetivo
        if efetivo == "dados":
            self.frame_json.grid_remove()
            self.frame_dados.grid(row=0, column=0, sticky="nsew")
            if self.bt_exec_ep.winfo_manager() == "pack":
                self.bt_exec_ep.pack_forget()
            self._listar_dados()
        else:
            self.frame_dados.grid_remove()
            self.frame_json.grid(row=0, column=0, sticky="nsew")
            if self.bt_exec_ep.winfo_manager() != "pack":
                self.bt_exec_ep.pack(side="left", padx=(6, 0), after=self.bt_acoes)
            spec = self._endpoint_atual
            titulo = f"JSON — {spec.metodo} {spec.caminho_completo}" if spec else "JSON"
            self.painel_dir.config(text=titulo)

    def _itens_menu_acoes(self) -> list[tuple[str, object | None, bool, bool]]:
        """Retorna lista de (rotulo, cmd, habilitado, perigo) do menu Ações ▾ adaptado ao contexto."""
        tipo, chave = self._recurso_dados_atual()
        eh_local = tipo == "local"
        eh_pedidos = tipo == "retorno" and chave == "pedidos_erp"
        eh_titulos = tipo == "retorno" and chave == "titulos_erp"
        em_dados = self._modo_painel_dir == "dados"
        spec = self._endpoint_atual
        res = self._resultados_endpoints.get(spec.id) if spec else None
        tem_arq = bool(res and res.ok and res.spec.tipo_resposta in ("xml", "pdf"))

        itens: list[tuple[str, object | None, bool, bool]] = []
        if tipo is not None:
            if em_dados:
                itens.append(("Abrir JSON", lambda: self._alternar_painel_dir("json", explicito=True), True, False))
            else:
                itens.append(("Ver dados", lambda: self._alternar_painel_dir("dados", explicito=True), True, False))
            itens.append(("---", None, False, False))

        itens.append(("Executar endpoint", self._executar_endpoint_selecionado, spec is not None, False))
        if tem_arq:
            itens.append(("Salvar XML / DANFE…", self._salvar_resposta_binaria_endpoint, True, False))
        if self._resultados_endpoints or self._status_recurso or self._sinal_status:
            itens.append(("Limpar status", self._limpar_resultados_endpoints, True, False))

        if eh_local:
            itens.append(("---", None, False, False))
            itens.append(("Novo registro", self._novo_dado, True, False))
            if em_dados:
                itens.append(("Editar registro", self._editar_dado, True, False))
            itens.append(("Conferir formato", self._conferir_dados, True, False))
            itens.append(("Importar pasta CSV", self._importar_pasta, True, False))
            itens.append(("Exportar CSV…", self._exportar_csv, True, False))
            if em_dados:
                itens.append(("---", None, False, False))
                itens.append(("Inativar no ERP", self._inativar_dado, True, True))
                itens.append(("Excluir só local", self._excluir_dado, True, True))
        elif tipo == "retorno" and em_dados:
            itens.append(("---", None, False, False))
            itens.append(("Ver detalhe", self._editar_dado, True, False))
            if eh_pedidos:
                itens.append(("---", None, False, False))
                itens.append(("Cancelar pedido no ERP", self._inativar_dado, True, True))
            elif eh_titulos:
                itens.append(("---", None, False, False))
                itens.append(("Cancelar título no ERP", self._inativar_dado, True, True))
        return itens

    def _abrir_menu_acoes(self) -> None:
        self._menu_acoes.delete(0, "end")
        for rotulo, cmd, habilitado, perigo in self._itens_menu_acoes():
            if rotulo == "---":
                self._menu_acoes.add_separator()
            else:
                opts: dict[str, object] = {
                    "label": rotulo,
                    "command": cmd,
                    "state": "normal" if habilitado else "disabled",
                }
                if perigo:
                    opts.update(foreground=VERMELHO, activeforeground=VERMELHO, activebackground=VERMELHO_BG)
                self._menu_acoes.add_command(**opts)
        bx = self.bt_acoes.winfo_rootx()
        by = self.bt_acoes.winfo_rooty()
        try:
            self._menu_acoes.tk_popup(bx, by)
        finally:
            self._menu_acoes.grab_release()

    def _ao_alternar_carga_completa(self) -> None:
        completa = bool(self.var_carga_completa_bap.get())
        if completa:
            self.var_zerar_bap.set(True)
            self.chk_zerar_bap.state(["disabled"])
            if self.faixa_aviso_completa.winfo_manager() != "pack":
                self.faixa_aviso_completa.pack(fill="x", pady=(0, 6), before=self.corpo_ep)
        else:
            self.chk_zerar_bap.state(["!disabled"])
            if self.faixa_aviso_completa.winfo_manager() == "pack":
                self.faixa_aviso_completa.pack_forget()

    def _mostrar_erro_403(self, erro: ErroAmigavel | None) -> None:
        self._erro_403_atual = erro
        if erro is None:
            if self.faixa_403.winfo_manager() == "pack":
                self.faixa_403.pack_forget()
            return
        escopo = f" · Falta escopo: {erro.escopo_requerido}" if erro.escopo_requerido else ""
        req = f" · {erro.request_id}" if erro.request_id else ""
        self.lbl_403_resumo.config(
            text=f"✖ HTTP 403 ({erro.codigo or 'ESCOPO_INSUFICIENTE'}) em {erro.endpoint or '-'}{escopo}{req}"
        )
        if self.faixa_403.winfo_manager() != "pack":
            self.faixa_403.pack(fill="x", pady=(0, 6), before=self.corpo_ep)

    def _mostrar_saude_servidor(self, resumo: dict | None) -> None:
        if resumo is None:
            if self.faixa_saude.winfo_manager() == "pack":
                self.faixa_saude.pack_forget()
            return
        nivel = str(resumo.get("nivel") or "erro")
        texto = str(resumo.get("resumo") or "Sem resposta do servidor.")
        bg, fg, icone = {
            "ok": (VERDE_BG, VERDE, "●"),
            "aviso": (AMBAR_BG, AMBAR, "⚠"),
            "erro": (VERMELHO_BG, VERMELHO, "✖"),
        }.get(nivel, (VERMELHO_BG, VERMELHO, "✖"))
        self.faixa_saude.config(bg=bg, highlightbackground=fg)
        self.lbl_saude_resumo.config(text=f"{icone} {texto}", bg=bg, fg=fg)
        self.bt_fechar_saude.config(bg=bg, fg=fg)
        if self.faixa_saude.winfo_manager() != "pack":
            self.faixa_saude.pack(fill="x", pady=(0, 6), before=self.corpo_ep)

    def _atualizar_estado_execucao(self) -> None:
        if hasattr(self, "lbl_estado"):
            if self.rodando:
                self.lbl_estado.config(text="Sincronizando…", foreground=AZUL_NOITE)
            elif self.automatico:
                self.lbl_estado.config(text=f"Auto ativo ({self.empresa.intervalo_min}m)", foreground=VERDE)
            else:
                self.lbl_estado.config(text="", foreground=TEXTO_SEC)
        if hasattr(self, "bt_parar"):
            self.bt_parar.state(["!disabled"] if self.rodando else ["disabled"])

    def _status_coluna_endpoint(self, spec: ep.EspecificacaoEndpoint) -> tuple[str, str, str]:
        """Retorna (http_txt, status_txt, tag) sem travessões duplicados."""
        res = self._resultados_endpoints.get(spec.id)
        if res is not None:
            st = res.resposta.status
            if res.ok:
                if res.spec.tipo_resposta == "xml":
                    return str(st), "✔ XML", "ok"
                if res.spec.tipo_resposta == "pdf":
                    return str(st), "✔ PDF", "ok"
                return str(st), f"✔ {res.latencia_ms}ms", "ok"
            if st == 403:
                return "403", "✖ Escopo", "erro"
            if st in (404, 409, 412, 422):
                return str(st), "⚠ Pré-cond.", "alerta"
            return str(st), "✖ Erro", "erro"

        if spec.publico:
            return "", "Público", ""
        if spec.caminho_completo == "/v1/sinal" and self._sinal_status is not None:
            ok, txt = self._sinal_status
            return ("200", f"✔ {txt}", "ok") if ok else ("", f"✖ {txt}", "erro")

        chave_rec = f"/v1/{spec.recurso}"
        if chave_rec in self._status_recurso:
            lib, sit = self._status_recurso[chave_rec]
            if lib:
                return "200", "✔ Liberado", "ok"
            if "403" in sit:
                return "403", "✖ Escopo", "erro"
            return "", f"✖ {sit[:14]}", "erro"
        return "", "", ""

    def _listar_endpoints(self) -> None:
        rec = self._recurso_combo_ep()
        met = self.var_ep_metodo.get() if hasattr(self, "var_ep_metodo") else "Todos"
        busca = self.var_ep_busca.get().strip().lower() if hasattr(self, "var_ep_busca") else ""
        sel_anterior = self.grade_ep.selection()[0] if self.grade_ep.selection() else None

        self._endpoints_filtrados = []
        self.grade_ep.delete(*self.grade_ep.get_children())
        for spec in ep.CATALOGO_ENDPOINTS_REST:
            if rec != "todos" and spec.recurso != rec:
                continue
            if met != "Todos" and spec.metodo != met:
                continue
            if busca and busca not in spec.caminho_completo.lower() and busca not in spec.escopo.lower() and busca not in spec.resumo.lower():
                continue
            self._endpoints_filtrados.append(spec)
            http_txt, status_txt, tag = self._status_coluna_endpoint(spec)
            self.grade_ep.insert(
                "", "end", iid=spec.id,
                values=(spec.metodo, spec.caminho_completo, http_txt, status_txt),
                tags=(tag,) if tag else (),
            )
        self.lbl_ep_cont.config(text=f"{len(self._endpoints_filtrados)}/{len(ep.CATALOGO_ENDPOINTS_REST)}")
        if sel_anterior and sel_anterior in self.grade_ep.get_children():
            self.grade_ep.selection_set(sel_anterior)
        elif self._endpoints_filtrados:
            alvo = next((e for e in self._endpoints_filtrados if e.recurso in REC_PARA_CAD), self._endpoints_filtrados[0])
            self.grade_ep.selection_set(alvo.id)
            self.grade_ep.see(alvo.id)
            self._ao_selecionar_endpoint()

    def _ao_selecionar_endpoint(self) -> None:
        sel = self.grade_ep.selection()
        if not sel:
            return
        spec = ep.ENDPOINTS_POR_ID.get(sel[0])
        if not spec:
            return
        self._endpoint_atual = spec
        self._preencher_painel_json(spec)
        # Respeita a preferência do usuário (volta a Dados automaticamente ao sair de /v1/sinal ou /v1/lotes)
        self._alternar_painel_dir(self._preferencia_painel_dir, explicito=False)

    def _preencher_painel_json(self, spec: ep.EspecificacaoEndpoint) -> None:
        badge_ro = " · Somente leitura" if spec.somente_leitura else ""
        if spec.publico and not spec.escopo:
            meta = f"Acesso público{badge_ro}"
        else:
            esc = spec.escopo or "autenticado"
            mod_txt = f" · Módulo: {spec.modulo}" if spec.modulo else ""
            meta = f"Escopo: {esc}{mod_txt}{badge_ro}"
        self.lbl_ep_meta.config(text=f"{spec.resumo}\n{meta}")

        params, query, corpo = ep.gerar_exemplo_endpoint(
            spec, banco=self.banco, conector_id=self.empresa.conector_id, versao_simulador=VERSAO_SIMULADOR,
        )
        p_nomes = spec.parametros_caminho
        if not p_nomes:
            self.var_ep_param1.set("")
            self.var_ep_param2.set("")
            self.linha_ep_params.grid_remove()
        else:
            self.linha_ep_params.grid()
            self.lbl_ep_p1.config(text=f"{{{p_nomes[0]}}}:")
            self.ent_ep_param1.state(["!disabled"])
            self.var_ep_param1.set(params.get(p_nomes[0], ""))
            if len(p_nomes) >= 2:
                self.lbl_ep_p2.config(text=f"{{{p_nomes[1]}}}:")
                self.lbl_ep_p2.grid()
                self.ent_ep_param2.grid()
                self.ent_ep_param2.state(["!disabled"])
                self.var_ep_param2.set(params.get(p_nomes[1], ""))
            else:
                self.var_ep_param2.set("")
                self.lbl_ep_p2.grid_remove()
                self.ent_ep_param2.grid_remove()

        self.var_ep_query.set(query)
        self.txt_ep_corpo.config(state="normal")
        self.txt_ep_corpo.delete("1.0", "end")
        if spec.tem_corpo and corpo is not None:
            self.frame_json.rowconfigure(4, weight=1)
            self.q_ep_req.grid()
            self.txt_ep_corpo.insert("1.0", json.dumps(corpo, ensure_ascii=False, indent=2))
        else:
            self.txt_ep_corpo.config(state="disabled")
            self.q_ep_req.grid_remove()
            self.frame_json.rowconfigure(4, weight=0)
        self._atualizar_url_endpoint()
        self._exibir_resultado_endpoint(self._resultados_endpoints.get(spec.id))

    def _coletar_params_endpoint(self, spec: ep.EspecificacaoEndpoint) -> dict[str, str]:
        p_nomes = spec.parametros_caminho
        params: dict[str, str] = {}
        if len(p_nomes) >= 1:
            params[p_nomes[0]] = self.var_ep_param1.get().strip()
        if len(p_nomes) >= 2:
            params[p_nomes[1]] = self.var_ep_param2.get().strip()
        return params

    def _atualizar_url_endpoint(self) -> None:
        spec = self._endpoint_atual
        if not spec:
            self.lbl_ep_url.config(text="")
            return
        try:
            cam = ep.montar_caminho_endpoint(spec, self._coletar_params_endpoint(spec), self.var_ep_query.get().strip())
            self.lbl_ep_url.config(text=f"{self.empresa.erp_url.rstrip('/')}{k.PREFIXO_REST}{cam}")
        except ValueError as e:
            self.lbl_ep_url.config(text=f"Parâmetro pendente: {e}")

    def _exibir_resultado_endpoint(self, res: ResultadoSimulacaoEndpoint | None) -> None:
        self.txt_ep_resp.config(state="normal")
        self.txt_ep_resp.delete("1.0", "end")
        if res is None:
            self.lbl_ep_resp_status.config(text="Resposta:", foreground=TEXTO_APOIO)
            self.txt_ep_resp.config(state="disabled")
            return

        ct = res.resposta.content_type or ("application/json" if res.resposta.json is not None else "texto")
        req_txt = f" · {res.request_id}" if res.request_id else ""
        if res.ok:
            self.lbl_ep_resp_status.config(
                text=f"✔ HTTP {res.resposta.status} · {res.latencia_ms} ms · {ct}{req_txt}", foreground=VERDE
            )
        else:
            self.lbl_ep_resp_status.config(
                text=f"✖ HTTP {res.resposta.status} · {res.latencia_ms} ms · {res.erro.codigo if res.erro else 'ERRO'}{req_txt}",
                foreground=VERMELHO,
            )

        if res.spec.tipo_resposta == "pdf" and res.ok:
            self.txt_ep_resp.insert(
                "1.0",
                f"DANFE PDF recebido ({len(res.resposta.conteudo_bytes)} bytes).\n"
                "Use 'Ações ▾ → Salvar XML / DANFE…' para gravar o arquivo.",
            )
        elif res.spec.tipo_resposta == "xml" and res.ok:
            self.txt_ep_resp.insert("1.0", res.resposta.texto or res.resposta.conteudo_bytes.decode("utf-8", errors="replace"))
        elif res.erro and res.resposta.status == 403:
            bloco = [res.erro.mensagem]
            if res.erro.passos:
                bloco.append("\nComo resolver:\n" + "\n".join(res.erro.passos))
            self.txt_ep_resp.insert("1.0", "\n".join(bloco))
        elif res.resposta.json is not None:
            self.txt_ep_resp.insert("1.0", json.dumps(res.resposta.json, ensure_ascii=False, indent=2))
        elif res.resposta.texto:
            self.txt_ep_resp.insert("1.0", res.resposta.texto)
        elif res.erro:
            self.txt_ep_resp.insert("1.0", res.erro.mensagem)
        else:
            self.txt_ep_resp.insert("1.0", f"(sem corpo · HTTP {res.resposta.status})")
        self.txt_ep_resp.config(state="disabled")

    def _registrar_resultado_ep_ui(self, res: ResultadoSimulacaoEndpoint) -> None:
        self._resultados_endpoints[res.spec.id] = res
        if res.spec.id in self.grade_ep.get_children():
            http_txt, status_txt, tag = self._status_coluna_endpoint(res.spec)
            self.grade_ep.item(
                res.spec.id,
                values=(res.spec.metodo, res.spec.caminho_completo, http_txt, status_txt),
                tags=(tag,) if tag else (),
            )
        if self._endpoint_atual and self._endpoint_atual.id == res.spec.id:
            self._exibir_resultado_endpoint(res)

    def _limpar_resultados_endpoints(self) -> None:
        self._resultados_endpoints.clear()
        self._status_recurso.clear()
        self._sinal_status = None
        self._mostrar_erro_403(None)
        self._mostrar_saude_servidor(None)
        self._listar_endpoints()
        self._exibir_resultado_endpoint(None)

    # ------------------------------------------------------------------------------------------------------- Painel de Dados (dentro de Endpoints)
    def _listar_dados(self) -> None:
        tipo, chave = self._recurso_dados_atual()
        self.grade_dados.delete(*self.grade_dados.get_children())
        if tipo is None or chave is None:
            return
        busca = self.var_busca_dados.get().strip() if hasattr(self, "var_busca_dados") else ""
        centradas = {"ativo", "uf", "conta_como_real"}
        if tipo == "local":
            cols = k.colunas(chave)
            self.grade_dados["columns"] = cols
            for c in cols:
                self.grade_dados.heading(c, text=c)
                self.grade_dados.column(
                    c, width=self._largura_coluna_dados(c), anchor="center" if c in centradas else "w", stretch=False
                )
            linhas = self.banco.linhas(chave, busca, 1000)
            for ln in linhas:
                self.grade_dados.insert("", "end", iid=ln["external_id"], values=[k.valor_exibido(c, ln.get(c)) for c in cols])
            total = self.banco.contar(chave)
            self.painel_dir.config(text=f"Dados — {k.ROTULOS[chave]} ({_fmt_int(total)})")
            txt_info = f"Exibindo {_fmt_int(len(linhas))} de {_fmt_int(total)}" if len(linhas) < total else ""
        else:
            cols = k.COLUNAS_RETORNO[chave]
            self.grade_dados["columns"] = cols
            for c in cols:
                self.grade_dados.heading(c, text=c)
                self.grade_dados.column(
                    c, width=self._largura_coluna_dados(c), anchor="center" if c in centradas else "w", stretch=False
                )
            linhas = self.banco.listar_recebidos(chave, busca, 1000)
            for ln in linhas:
                self.grade_dados.insert("", "end", iid=str(ln["id"]), values=[k.valor_exibido(c, ln.get(c)) for c in cols])
            total = self.banco.contar_recebidos(chave)
            rec = k.TABELA_PARA_RECURSO_RETORNO[chave]
            rot = str(k.RECURSOS_RETORNO_ERP[rec]["rotulo_curto"])
            sufixo_ro = " · Somente leitura" if chave == "notas_fiscais_erp" else ""
            self.painel_dir.config(text=f"Recebidos do ERP — {rot} ({_fmt_int(total)}){sufixo_ro}")
            txt_info = f"Exibindo {_fmt_int(len(linhas))} de {_fmt_int(total)}" if len(linhas) < total else ""

        if txt_info:
            self.lbl_dados_info.config(text=txt_info)
            if self.lbl_dados_info.winfo_manager() != "pack":
                self.lbl_dados_info.pack(side="right", padx=(8, 0))
        elif self.lbl_dados_info.winfo_manager() == "pack":
            self.lbl_dados_info.pack_forget()

    def _dado_selecionado(self) -> dict | None:
        sel = self.grade_dados.selection()
        if not sel:
            messagebox.showinfo("Dados", "Selecione uma linha na tabela de dados.")
            return None
        tipo, chave = self._recurso_dados_atual()
        if tipo == "local" and chave:
            return next((ln for ln in self.banco.linhas(chave, sel[0], 50) if ln["external_id"] == sel[0]), None)
        if tipo == "retorno" and chave:
            return next((ln for ln in self.banco.listar_recebidos(chave, sel[0], 50) if str(ln["id"]) == sel[0]), None)
        return None

    def _novo_dado(self) -> None:
        tipo, cad = self._recurso_dados_atual()
        if tipo != "local" or not cad:
            return
        self._formulario(cad, {c: "" for c in k.colunas(cad)}, novo=True)

    def _editar_dado(self) -> None:
        tipo, chave = self._recurso_dados_atual()
        if tipo is None or not chave:
            return
        ln = self._dado_selecionado()
        if not ln:
            return
        if tipo == "local":
            self._formulario(chave, ln, novo=False)
        else:
            rec = k.TABELA_PARA_RECURSO_RETORNO[chave]
            rot = str(k.RECURSOS_RETORNO_ERP[rec]["rotulo_curto"])
            linhas_txt = [f"{col}: {k.valor_exibido(col, ln.get(col))}" for col in k.COLUNAS_RETORNO[chave]]
            if chave == "notas_fiscais_erp":
                linhas_txt.append("\nNota fiscal autorizada é somente leitura.")
            messagebox.showinfo(f"Detalhe · {rot}", "\n".join(linhas_txt))

    def _dica_formulario(self, cols_form: list[str]) -> str:
        partes = ["Booleanos: 1/0"]
        if any("cents" in c for c in cols_form):
            partes.append("Valores em centavos (2899 = R$ 28,99)")
        if any("data" in c or "validade" in c or "vencimento" in c for c in cols_form):
            partes.append("Datas: AAAA-MM-DD")
        if any("codigo_uf" in c or "codigo_municipio" in c for c in cols_form):
            partes.append("IBGE: UF (2d) + município (7d)")
        if any(c in ("categorias_liberadas", "formas_pagamento", "prazos_pagamento", "arvore_catalogo") for c in cols_form):
            partes.append("Listas separadas por |")
        return " · ".join(partes)

    def _formulario(self, cad: str, linha: dict, novo: bool) -> None:
        jan = tk.Toplevel(self)
        jan.title(("Novo · " if novo else "Editar · ") + k.ROTULOS[cad])
        jan.configure(bg=PEROLA)
        jan.transient(self)
        jan.bind("<Escape>", lambda _e: jan.destroy())
        corpo = ttk.Frame(jan, padding=12)
        corpo.pack(fill="both", expand=True)
        vs: dict[str, tk.StringVar] = {}
        obrig = {c.nome for c in k.CAMPOS[cad] if c.obrigatorio} | {"external_id"}
        cols_form = [col for col in k.colunas(cad) if col != "alterado_em"]
        num_colunas = 3 if len(cols_form) > 36 else (2 if len(cols_form) > 18 else 1)
        linhas_por_col = (len(cols_form) + num_colunas - 1) // num_colunas
        colspan_total = num_colunas * 2
        largura_entry = 22 if num_colunas == 3 else (32 if num_colunas == 2 else 50)
        for i, c in enumerate(cols_form):
            col_bloco = (i // linhas_por_col) if num_colunas > 1 else 0
            row_i = (i % linhas_por_col) if num_colunas > 1 else i
            col_base = col_bloco * 2
            pad_lbl = (14, 6) if col_bloco > 0 else (0, 6)
            ttk.Label(corpo, text=c + (" *" if c in obrig else "")).grid(row=row_i, column=col_base, sticky="w", pady=2, padx=pad_lbl)
            vs[c] = tk.StringVar(value=linha.get(c) or ("1" if c == "ativo" and novo else ""))
            ent = ttk.Entry(corpo, textvariable=vs[c], width=largura_entry)
            ent.grid(row=row_i, column=col_base + 1, sticky="w", pady=2)
            if c == "external_id" and not novo:
                ent.state(["disabled"])
        linha_base = linhas_por_col + 1
        ttk.Label(corpo, text=self._dica_formulario(cols_form), style="Apoio.TLabel").grid(
            row=linha_base, column=0, columnspan=colspan_total, sticky="w", pady=(8, 0)
        )
        var_enviar = tk.BooleanVar(value=False)
        chk = ttk.Checkbutton(corpo, text="Enviar também ao ERP agora", variable=var_enviar)
        chk.grid(row=linha_base + 1, column=0, columnspan=colspan_total, sticky="w", pady=(4, 0))
        if self.empresa.modo_api != config.MODO_REST_V1:
            chk.state(["disabled"])

        def gravar() -> None:
            dados = {c: v.get().strip() for c, v in vs.items()}
            _, erros = k.para_registro(cad, dados)
            if erros and not messagebox.askyesno("Conferência", "O ERP vai recusar esta linha:\n\n" + "\n".join(erros) + "\n\nGravar mesmo assim?"):
                return
            self.banco.gravar(cad, dados)
            enviar_agora = bool(var_enviar.get()) and self.empresa.modo_api == config.MODO_REST_V1
            campos_alt = {c for c, val in dados.items() if (linha.get(c) or "") != val}
            jan.destroy()
            self._listar_dados()
            if enviar_agora:
                if novo:
                    self._executar_unitario_post(cad, dados)
                elif campos_alt:
                    self._executar_unitario_patch(cad, dados["external_id"], dados, campos_alt)

        ttk.Button(corpo, text="Gravar", style="Primary.TButton", command=gravar).grid(
            row=linha_base + 2, column=0, sticky="w", pady=(10, 0)
        )
        ttk.Button(corpo, text="Cancelar", command=jan.destroy).grid(
            row=linha_base + 2, column=1, sticky="w", padx=(6, 0), pady=(10, 0)
        )

    def _executar_unitario_post(self, cad: str, dados: dict) -> None:
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return

        def rodar() -> None:
            try:
                with Banco(self.banco.caminho, inicializar=False) as banco_bg:
                    op = OperadorUnitario(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                    ok, resp, err, erros_fmt = op.criar(cad, dados)
                if erros_fmt:
                    self.fila.put(("log_erro", f"POST {k.ROTULOS[cad]}: formato inválido ({'; '.join(erros_fmt)})."))
                elif ok and resp:
                    self.fila.put(f"POST {k.ROTULOS[cad]}: {dados['external_id']} criado (HTTP {resp.status}).")
                elif err:
                    self.fila.put(("log_erro", f"POST {k.ROTULOS[cad]}: {err.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _executar_unitario_patch(self, cad: str, external_id: str, dados: dict, campos_alterados: set[str]) -> None:
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return

        def rodar() -> None:
            try:
                with Banco(self.banco.caminho, inicializar=False) as banco_bg:
                    op = OperadorUnitario(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                    ok, resp, err, erros_fmt = op.atualizar_parcial(cad, external_id, dados, campos_alterados)
                if erros_fmt:
                    self.fila.put(("log_erro", f"PATCH {k.ROTULOS[cad]}: formato inválido ({'; '.join(erros_fmt)})."))
                elif ok and resp:
                    self.fila.put(f"PATCH {k.ROTULOS[cad]}: {external_id} atualizado (HTTP {resp.status}).")
                elif err:
                    self.fila.put(("log_erro", f"PATCH {k.ROTULOS[cad]}: {err.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _inativar_dado(self) -> None:
        tipo, chave = self._recurso_dados_atual()
        if tipo == "retorno" and chave == "notas_fiscais_erp":
            messagebox.showwarning("Somente leitura", "Notas fiscais são somente leitura e não podem ser inativadas.")
            return
        ln = self._dado_selecionado()
        if not ln:
            return
        if tipo == "retorno" and chave == "pedidos_erp":
            motivo = simpledialog.askstring("Cancelar pedido", f"Informe o motivo para cancelar o pedido {ln.get('numero_erp') or ln['id']}:")
            if not motivo:
                return
            cli = self._cliente(exigir_rest=True)
            if not cli:
                return

            def rodar_cancel() -> None:
                try:
                    with Banco(self.banco.caminho, inicializar=False) as banco_bg:
                        op = OperadorUnitario(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                        ok, resp, err = op.cancelar_pedido(str(ln["id"]), motivo.strip())
                    if ok:
                        self.fila.put(f"Pedido {ln['id']} cancelado (HTTP {resp.status}).")
                    elif err:
                        self.fila.put(("log_erro", f"Cancelar pedido: {err.mensagem}"))
                except (ErroRede, ErroModoApi) as e:
                    self.fila.put(("log_erro", str(e)))
            self._em_fundo(rodar_cancel)
            return

        if tipo == "retorno" and chave == "titulos_erp":
            ref_tit = ln.get("external_id") or ln["id"]
            if not messagebox.askyesno("Cancelar título", f"Cancelar logicamente o título {ref_tit} no ERP?"):
                return
            cli = self._cliente(exigir_rest=True)
            if not cli:
                return

            def rodar_cancel_tit() -> None:
                try:
                    spec = ep.buscar_endpoint("DELETE", "/v1/titulos/{id}")
                    with Banco(self.banco.caminho, inicializar=False) as banco_bg:
                        sim = SimuladorEndpoints(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                        res = sim.executar(spec, params={"id": str(ln["id"])})
                    if res.ok:
                        self.fila.put(f"Título {ref_tit} cancelado no ERP (HTTP {res.resposta.status}).")
                    elif res.erro:
                        self.fila.put(("log_erro", f"Cancelar título: {res.erro.mensagem}"))
                except (ErroRede, ErroModoApi, ValueError) as e:
                    self.fila.put(("log_erro", str(e)))
            self._em_fundo(rodar_cancel_tit)
            return

        if tipo != "local" or not chave:
            return
        if messagebox.askyesno("Inativar", f"Inativar {ln['external_id']}? O ERP recebe a exclusão lógica (ativo = não)."):
            self.banco.inativar(chave, ln["external_id"])
            self._listar_dados()
            if self.empresa.modo_api == config.MODO_REST_V1 and config.ler_chave(self.empresa.conector_id):
                cli = self._cliente(exigir_rest=True)
                if cli:
                    def rodar_del() -> None:
                        try:
                            with Banco(self.banco.caminho, inicializar=False) as banco_bg:
                                op = OperadorUnitario(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                                ok, resp, err = op.inativar(chave, ln["external_id"])
                            if ok:
                                self.fila.put(f"DELETE {k.ROTULOS[chave]}: {ln['external_id']} inativado no ERP (HTTP {resp.status}).")
                            elif err:
                                self.fila.put(("log_erro", f"DELETE {k.ROTULOS[chave]}: {err.mensagem}"))
                        except (ErroRede, ErroModoApi, ValueError) as e:
                            self.fila.put(("log_erro", str(e)))
                    self._em_fundo(rodar_del)

    def _excluir_dado(self) -> None:
        tipo, cad = self._recurso_dados_atual()
        if tipo != "local" or not cad:
            return
        ln = self._dado_selecionado()
        if ln and messagebox.askyesno("Excluir", f"Excluir {ln['external_id']} só do banco simulado?\nNo ERP ele continua; para tirar de lá, use Inativar."):
            self.banco.excluir(cad, ln["external_id"])
            self._listar_dados()

    def _conferir_dados(self) -> None:
        tipo, cad = self._recurso_dados_atual()
        if tipo != "local" or not cad:
            return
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
        self._atualizar_resumo_base_local()
        self._listar_dados()

    def _exportar_csv(self) -> None:
        pasta = filedialog.askdirectory(title="Exportar os CSV para…")
        if pasta:
            n = sum(self.banco.exportar_csv(c, Path(pasta) / f"{c}.csv") for c in k.ORDEM)
            self._log(f"Exportados {n} registros para {pasta}.")

    # ------------------------------------------------------------------------------------------------------- Operações HTTP (Enviar / Receber / Testar tudo / Executar)
    def _enfileirar_403(self, erro: ErroAmigavel) -> None:
        self.fila.put(("erro_403", erro))

    def _cliente(self, exigir_rest: bool = False) -> ClienteApi | None:
        chave = config.ler_chave(self.empresa.conector_id)
        if not chave:
            messagebox.showwarning("Chave", "Informe a chave da API na aba Empresa e clique em Salvar configurações.")
            return None
        if exigir_rest and self.empresa.modo_api != config.MODO_REST_V1:
            messagebox.showwarning("Modo da API", "Esta operação requer o modo API REST (/v1). Altere na aba Empresa e salve.")
            return None
        return ClienteApi(self.empresa.erp_url, self.empresa.conector_id, chave, modo_api=self.empresa.modo_api)

    def _em_fundo(self, alvo) -> None:
        threading.Thread(target=alvo, daemon=True).start()

    def _pasta_bap_central_configurada(self) -> str:
        return (
            self.vars["pasta_bap_central"].get().strip()
            if hasattr(self, "vars") and "pasta_bap_central" in self.vars
            else self.empresa.pasta_bap_central
        )

    def _repo_bap_central_ativo(self) -> str:
        return (
            self.vars["repo_bap_central"].get().strip()
            if hasattr(self, "vars") and "repo_bap_central" in self.vars
            else self.empresa.repo_bap_central
        )

    def _atualizar_repo_bap_ao_abrir(self) -> None:
        pasta = (self.empresa.pasta_bap_central or "").strip()
        repo = (self.empresa.repo_bap_central or "").strip()
        if not pasta or not (repo or (Path(pasta) / ".git").exists()):
            return

        def rodar() -> None:
            try:
                garantir_repo_bap_central(pasta, url_repo=repo, aviso=self.fila.put)
            except Exception as e:  # noqa: BLE001
                self.fila.put(("log_erro", f"Carga externa (ao abrir): {e}"))
        self._em_fundo(rodar)

    def _enviar(self, confirmar: bool = True) -> None:
        if self.rodando:
            return
        cli = self._cliente()
        if not cli:
            return
        pasta_bap = self._pasta_bap_central_configurada()
        repo_bap = self._repo_bap_central_ativo()
        carga_completa = bool(self.var_carga_completa_bap.get())
        zerar_local = True if carga_completa else bool(self.var_zerar_bap.get())
        modo_envio = "completo" if carga_completa else "delta"

        if carga_completa and confirmar:
            passo_1 = (
                "1. Zerar o banco local e importar todos os cadastros da base externa;\n"
                if pasta_bap
                else "1. Enviar todos os cadastros ativos do banco local;\n"
            )
            ok = messagebox.askyesno(
                "Confirmar carga completa",
                "A carga completa vai:\n"
                + passo_1
                + "2. Enviar ao Macuxi ERP em modo completo, inativando registros antigos fora desta carga.\n\n"
                "Se mais de 30% de algum cadastro for inativado, o ERP pausa o lote para confirmação na aba Log.\n\n"
                "Deseja continuar?",
            )
            if not ok:
                return

        self.rodando = True
        self._atualizar_estado_execucao()

        if pasta_bap:
            banco_bap = Banco(self.banco.caminho, inicializar=False)
            self.sinc_bap = SincronizadorBapCentral(
                banco_bap, cli, pasta_bap,
                url_repo_bap_central=repo_bap, aviso=self.fila.put, ao_erro_403=self._enfileirar_403,
            )

            def rodar_bap() -> None:
                try:
                    res = self.sinc_bap.executar(
                        zerar_local=zerar_local, enviar_erp=True, salvar_pacote_vm=False,
                        codigo_empresa=self.empresa.subdominio_empresa or self.empresa.codigo_empresa_erp or "thathyany",
                        modo_envio=modo_envio,
                    )
                    envio = res.get("envio") or {}
                    parados = envio.get("parados") or []
                    rot_modo = "carga completa" if carga_completa else "delta"
                    self.fila.put(
                        f"Envio concluído ({rot_modo} · carga externa)."
                        + (f" Parados: {', '.join(k.ROTULOS[c] for c in parados)}." if parados else "")
                    )
                    self.fila.put(("dados_atualizados", None))
                except (ErroRede, FileNotFoundError, ValueError) as e:
                    self.fila.put(("log_erro", f"Envio: {e}"))
                finally:
                    banco_bap.close()
                    self.rodando = False
                    self.fila.put(("estado", None))
            self._em_fundo(rodar_bap)
            return

        banco_sinc = Banco(self.banco.caminho, inicializar=False)
        self.sinc = Sincronizador(banco_sinc, cli, aviso=self.fila.put, ao_erro_403=self._enfileirar_403)

        def rodar() -> None:
            try:
                rot_modo = "carga completa" if carga_completa else "delta"
                self.fila.put(f"Envio iniciado ({rot_modo} · {cli.prefixo}).")
                res = self.sinc.rodada(modo=modo_envio)
                self.fila.put("Envio concluído." + (f" Parados: {', '.join(k.ROTULOS[c] for c in res['parados'])}." if res["parados"] else ""))
            except ErroRede as e:
                self.fila.put(("log_erro", str(e)))
            finally:
                banco_sinc.close()
                self.rodando = False
                self.fila.put(("estado", None))
        self._em_fundo(rodar)

    def _receber(self) -> None:
        if self.rodando:
            return
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return
        self.rodando = True
        self._atualizar_estado_execucao()
        banco_receb = Banco(self.banco.caminho, inicializar=False)
        self.sinc_receb = SincronizadorRecebimento(
            banco_receb, cli, aviso=self.fila.put, ao_erro_403=self._enfileirar_403
        )

        def rodar() -> None:
            try:
                self.fila.put("Recebimento de pedidos, pré-cadastros, notas fiscais e títulos iniciado.")
                res = self.sinc_receb.rodada()
                self.fila.put(("recebidos", res))
                if res["bloqueados"]:
                    self.fila.put(("log_erro", f"Recebimento com bloqueio/erro em: {', '.join(res['bloqueados'])}."))
                else:
                    self.fila.put("Recebimento concluído sem bloqueios.")
            except (ErroRede, ErroModoApi) as e:
                self.fila.put(("log_erro", str(e)))
            finally:
                banco_receb.close()
                self.rodando = False
                self.fila.put(("estado", None))
        self._em_fundo(rodar)

    def _testar_tudo(self) -> None:
        cli = self._cliente()
        if not cli:
            return
        self.rodando = True
        self._atualizar_estado_execucao()

        def rodar() -> None:
            try:
                r_saude = cli.consultar_saude()
                info_saude = resumir_saude(r_saude)
                self.fila.put(("saude", info_saude))
                if info_saude["nivel"] == "erro":
                    self.fila.put(("log_erro", f"Saúde do servidor: {info_saude['resumo']}"))
                else:
                    self.fila.put(f"Saúde do servidor: {info_saude['resumo']}")
                res = cli.testar_permissoes()
                if not res["sinal_ok"]:
                    erro = res.get("erro_sinal")
                    msg = erro.mensagem if erro else explicar(res["sinal"])
                    self.fila.put(("sinal", (False, "Recusado")))
                    self.fila.put(("log_erro", f"Conexão recusada: {msg}"))
                    if erro and erro.status == 403:
                        self.fila.put(("erro_403", erro))
                    return
                self.fila.put(("sinal", (True, "Conectado")))
                self.fila.put(f"Conexão OK: POST {cli.prefixo}/sinal → HTTP 200 (conector {cli.conector_id} ativo).")
                if cli.modo_api == config.MODO_REST_V1:
                    self.fila.put(("permissoes", res))
                    total = len(res["permissoes"])
                    lib = sum(1 for p in res["permissoes"] if p["liberado"])
                    self.fila.put(f"Teste concluído: {lib}/{total} recursos liberados.")
            except ErroRede as e:
                self.fila.put(("saude", {"nivel": "erro", "resumo": str(e)}))
                self.fila.put(("sinal", (False, "Sem rede")))
                self.fila.put(("log_erro", str(e)))
            finally:
                self.rodando = False
                self.fila.put(("estado", None))
        self._em_fundo(rodar)

    def _atualizar_status_permissoes(self, resultado: dict) -> None:
        self._status_recurso.clear()
        for p in resultado.get("permissoes") or []:
            self._status_recurso[str(p["endpoint"])] = (bool(p.get("liberado")), str(p.get("situacao") or ""))
        erros_403 = resultado.get("erros_403") or []
        self._mostrar_erro_403(erros_403[0] if erros_403 else None)
        self._listar_endpoints()

    def _executar_endpoint_selecionado(self) -> None:
        spec = self._endpoint_atual
        if not spec:
            return
        self._alternar_painel_dir("json", explicito=True)
        if spec.publico:
            chave = config.ler_chave(self.empresa.conector_id) or ""
            cli = ClienteApi(self.empresa.erp_url, self.empresa.conector_id, chave, modo_api=config.MODO_REST_V1)
        else:
            cli = self._cliente(exigir_rest=True)
            if not cli:
                return
        params = self._coletar_params_endpoint(spec)
        query = self.var_ep_query.get().strip()
        corpo: dict | None = None
        if spec.tem_corpo:
            bruto = self.txt_ep_corpo.get("1.0", "end").strip()
            if bruto:
                try:
                    corpo = json.loads(bruto)
                except ValueError as e:
                    messagebox.showwarning("JSON inválido", f"Corrija o corpo JSON antes de executar:\n{e}")
                    return

        def rodar() -> None:
            try:
                with Banco(self.banco.caminho, inicializar=False) as banco_bg:
                    sim = SimuladorEndpoints(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                    res = sim.executar(spec, params=params, query=query, corpo=corpo)
                self.fila.put(("endpoint_res", res))
                if res.ok:
                    self.fila.put(f"Endpoint {res.spec.metodo} {res.caminho_resolvido} → HTTP {res.resposta.status} ({res.latencia_ms} ms).")
                elif res.erro:
                    self.fila.put(("log_erro", f"Endpoint {res.spec.id}: {res.erro.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _salvar_resposta_binaria_endpoint(self) -> None:
        if not self._endpoint_atual:
            return
        res = self._resultados_endpoints.get(self._endpoint_atual.id)
        if not res or not res.ok:
            return
        ext = ".pdf" if res.spec.tipo_resposta == "pdf" else ".xml"
        arq = filedialog.asksaveasfilename(
            title="Salvar resposta da NF-e",
            defaultextension=ext,
            filetypes=[("PDF DANFE", "*.pdf")] if ext == ".pdf" else [("XML NF-e", "*.xml")],
        )
        if not arq:
            return
        dados = res.resposta.conteudo_bytes or res.resposta.texto.encode("utf-8")
        Path(arq).write_bytes(dados)
        self._log(f"Arquivo salvo em {arq} ({len(dados)} bytes).")

    def _parar(self) -> None:
        if self.sinc:
            self.sinc.cancelado = True
        if self.sinc_receb:
            self.sinc_receb.cancelado = True
        if self.sinc_bap:
            self.sinc_bap.cancelar()
        self._log("Parada pedida: a operação em andamento termina no ERP; nada novo é enviado.")

    # ------------------------------------------------------------------------------------------------------- Aba 3: Log (Histórico por dia + Sessão + Pendências)
    def _montar_log(self) -> None:
        f = self.aba_log

        # Topo somente com filtros (Zero Presets de data)
        filtros = ttk.Frame(f)
        filtros.pack(fill="x", pady=(0, 6))
        ttk.Label(filtros, text="Operação:").pack(side="left")
        self.var_filtro_op = tk.StringVar(value=next(iter(FILTRO_OPERACAO.keys())))
        cb_op = ttk.Combobox(
            filtros, textvariable=self.var_filtro_op, values=list(FILTRO_OPERACAO.keys()), state="readonly", width=16
        )
        cb_op.pack(side="left", padx=6)
        cb_op.bind("<<ComboboxSelected>>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        ttk.Label(filtros, text="De:").pack(side="left", padx=(6, 0))
        self.var_data_de = tk.StringVar()
        self.ent_data_de = ttk.Entry(filtros, textvariable=self.var_data_de, width=11)
        self.ent_data_de.pack(side="left", padx=(4, 6))
        self.ent_data_de.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        ttk.Label(filtros, text="Até:").pack(side="left")
        self.var_data_ate = tk.StringVar()
        self.ent_data_ate = ttk.Entry(filtros, textvariable=self.var_data_ate, width=11)
        self.ent_data_ate.pack(side="left", padx=(4, 6))
        self.ent_data_ate.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        ttk.Label(filtros, text="(DD/MM/AAAA)", style="Apoio.TLabel").pack(side="left", padx=(0, 8))

        ttk.Label(filtros, text="Buscar:").pack(side="left")
        self.var_busca_hist = tk.StringVar()
        ent_bh = ttk.Entry(filtros, textvariable=self.var_busca_hist, width=22)
        ent_bh.pack(side="left", padx=6, fill="x", expand=True)
        ent_bh.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))
        ent_bh.bind("<KeyRelease>", lambda _e: self._listar_hist(mostrar_aviso_data=False))

        # Faixa única: Resumo do período (esq) + Pendências (dir)
        faixa_resumo = tk.Frame(f, bg=BRANCO, highlightbackground=AZUL_SUAVE, highlightthickness=1)
        faixa_resumo.pack(fill="x", pady=(0, 6))
        self.lbl_log_resumo = tk.Label(
            faixa_resumo, text="", bg=BRANCO, fg=AZUL_NOITE, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=5
        )
        self.lbl_log_resumo.pack(side="left")
        self.lbl_pendencias = tk.Label(
            faixa_resumo, text="Pendências: —",
            bg=BRANCO, fg=TEXTO_APOIO, font=("Segoe UI", 9), anchor="e", padx=10, pady=5,
        )
        self.lbl_pendencias.pack(side="right")

        # Grade principal por dia e por endpoint (11 colunas, zero corte e zero scroll horizontal em 1200 px)
        wrap_h = ttk.Frame(f)
        wrap_h.pack(fill="both", expand=True)
        cols = ["em", "operacao", "cadastro", "recurso_rest", "lote_id", "http_status", "status", "recebidas", "novas", "atualizadas", "com_erro"]
        rotulos = {
            "em": "Data/hora", "operacao": "Operação", "cadastro": "Recurso",
            "recurso_rest": "Endpoint", "lote_id": "Lote / ID", "http_status": "HTTP",
            "status": "Situação", "recebidas": "Qtd", "novas": "Novas", "atualizadas": "Atual.", "com_erro": "Erros",
        }
        larguras = {
            "em": 158, "operacao": 118, "cadastro": 138, "recurso_rest": 150,
            "lote_id": 108, "http_status": 48, "status": 196, "recebidas": 50, "novas": 56, "atualizadas": 56, "com_erro": 52,
        }
        alinhamento = {"http_status": "center", "recebidas": "e", "novas": "e", "atualizadas": "e", "com_erro": "e"}
        self.hist = ttk.Treeview(wrap_h, columns=cols, show="headings", selectmode="browse")
        for c in cols:
            self.hist.heading(c, text=rotulos[c])
            self.hist.column(c, width=larguras[c], anchor=alinhamento.get(c, "w"), stretch=(c == "recurso_rest"))
        self.hist.tag_configure("erro", foreground=VERMELHO)
        self.hist.tag_configure("alerta", foreground=AMBAR)
        self.hist.tag_configure("ok", foreground=VERDE)
        sy = ttk.Scrollbar(wrap_h, orient="vertical", command=self.hist.yview)
        sx = ttk.Scrollbar(wrap_h, orient="horizontal", command=self.hist.xview)
        self.hist.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.hist.grid(row=0, column=0, sticky="nsew")
        sy.grid(row=0, column=1, sticky="ns")
        sx.grid(row=1, column=0, sticky="ew")
        wrap_h.rowconfigure(0, weight=1)
        wrap_h.columnconfigure(0, weight=1)
        self.hist.bind("<Double-1>", self._ver_erros)
        self.hist.bind("<<TreeviewSelect>>", lambda _e: self._atualizar_detalhe_hist())

        # Painel inferior duplo: Sessão (esq) + Erros por linha (dir)
        inferior = ttk.Frame(f)
        inferior.pack(fill="x", pady=(6, 8))
        inferior.columnconfigure(0, weight=1, uniform="log_inf")
        inferior.columnconfigure(1, weight=1, uniform="log_inf")

        q_txt = ttk.LabelFrame(inferior, text="Sessão", padding=6)
        q_txt.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        q_txt.rowconfigure(0, weight=1)
        q_txt.columnconfigure(0, weight=1)
        self.txt = tk.Text(
            q_txt, height=5, wrap="word", state="disabled", font=("Consolas", 9),
            bg=BRANCO, fg=GRAFITE, relief="flat", padx=4, pady=2,
        )
        self.txt.tag_configure("erro", foreground=VERMELHO)
        slog = ttk.Scrollbar(q_txt, orient="vertical", command=self.txt.yview)
        self.txt.configure(yscrollcommand=slog.set)
        self.txt.grid(row=0, column=0, sticky="nsew")
        slog.grid(row=0, column=1, sticky="ns")

        q_det = ttk.LabelFrame(inferior, text="Erros por linha", padding=6)
        q_det.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self.lbl_hist_detalhe = ttk.Label(q_det, text="", style="CardApoio.TLabel", wraplength=520, justify="left")

        wrap_err = ttk.Frame(q_det, style="Card.TFrame")
        wrap_err.pack(fill="both", expand=True)
        wrap_err.rowconfigure(0, weight=1)
        wrap_err.columnconfigure(0, weight=1)
        self.grade_erros = ttk.Treeview(
            wrap_err, columns=("external_id", "campo", "codigo", "mensagem"), show="headings", height=3
        )
        for col, tit, larg in [
            ("external_id", "ID externo", 105),
            ("campo", "Campo", 95),
            ("codigo", "Código", 110),
            ("mensagem", "Mensagem", 200),
        ]:
            self.grade_erros.heading(col, text=tit)
            self.grade_erros.column(col, width=larg, stretch=(col == "mensagem"))
        s_err = ttk.Scrollbar(wrap_err, orient="vertical", command=self.grade_erros.yview)
        self.grade_erros.configure(yscrollcommand=s_err.set)
        self.grade_erros.grid(row=0, column=0, sticky="nsew")
        s_err.grid(row=0, column=1, sticky="ns")
        self._wrap_erros = wrap_err

        # Rodapé único da aba Log (todos os botões não-destrutivos juntos à esquerda)
        rodape = ttk.Frame(f)
        rodape.pack(fill="x")
        ttk.Button(rodape, text="Atualizar", style="Primary.TButton", command=self._atualizar_log_e_pendencias).pack(side="left")
        self.bt_exportar_hist_txt = ttk.Button(rodape, text="Exportar TXT", command=self._exportar_historico_txt)
        self.bt_exportar_hist_txt.pack(side="left", padx=(6, 0))
        self.bt_confirmar_inativacao = ttk.Button(
            rodape, text="Confirmar inativação (30%)", command=self._confirmar_inativacao
        )
        self.bt_confirmar_inativacao.pack(side="left", padx=(6, 0))
        self.bt_confirmar_inativacao.state(["disabled"])
        ttk.Button(rodape, text="Limpar filtros", command=self._limpar_filtros_hist).pack(side="left", padx=(6, 0))

        self._listar_hist()

    def _atualizar_log_e_pendencias(self) -> None:
        self._listar_hist(mostrar_aviso_data=True)
        chave = config.ler_chave(self.empresa.conector_id)
        if not chave:
            self.lbl_pendencias.config(text="Pendências: sem chave", fg=TEXTO_APOIO)
            return
        cli = ClienteApi(self.empresa.erp_url, self.empresa.conector_id, chave, modo_api=self.empresa.modo_api)
        self.lbl_pendencias.config(text="Pendências: consultando…", fg=TEXTO_SEC)

        def rodar() -> None:
            try:
                pendentes_nao_zero = []
                total_pend = 0
                with Banco(self.banco.caminho, inicializar=False) as banco_bg:
                    for c in k.ORDEM:
                        r = cli.cursor(c)
                        if r.status != 200:
                            self.fila.put(("pendencias_txt", (f"Pendências: HTTP {r.status} em {k.ROTULOS[c]}", VERMELHO)))
                            return
                        qtd = banco_bg.pendentes(c, (r.json or {}).get("cursor"))
                        total_pend += qtd
                        if qtd > 0:
                            pendentes_nao_zero.append(f"{k.ROTULOS[c]}: {qtd}")
                if total_pend == 0:
                    self.fila.put(("pendencias_txt", ("Pendências: 0", VERDE)))
                else:
                    resumo = " · ".join(pendentes_nao_zero[:4]) + ("…" if len(pendentes_nao_zero) > 4 else "")
                    self.fila.put(("pendencias_txt", (f"Pendências ({total_pend}): {resumo}", AMBAR)))
            except ErroRede:
                self.fila.put(("pendencias_txt", ("Pendências: ERP inacessível", VERMELHO)))
        self._em_fundo(rodar)

    def _limpar_filtros_hist(self) -> None:
        self.var_filtro_op.set(next(iter(FILTRO_OPERACAO.keys())))
        self.var_data_de.set("")
        self.var_data_ate.set("")
        self.var_busca_hist.set("")
        self._listar_hist()

    def _ler_intervalo_datas_hist(self, mostrar_aviso: bool = False) -> tuple[bool, object | None, object | None]:
        de_txt = self.var_data_de.get().strip() if hasattr(self, "var_data_de") else ""
        ate_txt = self.var_data_ate.get().strip() if hasattr(self, "var_data_ate") else ""
        try:
            de_dt = parsear_data_filtro(de_txt)
            ate_dt = parsear_data_filtro(ate_txt)
        except ValueError as exc:
            if mostrar_aviso:
                messagebox.showwarning("Filtro de data", str(exc))
            return False, None, None
        if de_dt and ate_dt and de_dt > ate_dt:
            if mostrar_aviso:
                messagebox.showwarning("Filtro de data", "A data inicial ('De') não pode ser maior que a data final ('Até').")
            return False, None, None
        return True, de_dt, ate_dt

    def _listar_hist(self, mostrar_aviso_data: bool = False) -> bool:
        ok_datas, de_dt, ate_dt = self._ler_intervalo_datas_hist(mostrar_aviso=mostrar_aviso_data)
        if not ok_datas:
            return False
        op_filtro = FILTRO_OPERACAO.get(self.var_filtro_op.get(), "todas") if hasattr(self, "var_filtro_op") else "todas"
        busca = self.var_busca_hist.get().strip() if hasattr(self, "var_busca_hist") else ""
        self._historico_atual = self.banco.historico(
            limite=1000, operacao=op_filtro, filtro=busca, data_de=de_dt, data_ate=ate_dt,
        )
        self.hist.delete(*self.hist.get_children())
        n_ok = n_alerta = n_erro = 0
        for i, h in enumerate(self._historico_atual):
            op_cod = h.get("operacao") or "lote"
            op_rot = ROTULO_OPERACAO.get(op_cod, op_cod)
            cad_key = h.get("cadastro") or ""
            cad_rot = k.ROTULOS.get(cad_key, k.ROTULOS_RECURSOS_REST.get(cad_key, cad_key))
            status = str(h.get("status") or "")
            http_st = h.get("http_status")
            tag = ""
            if status.startswith("pre_condicao") or status in ("concluido_com_erros", "aguardando_confirmacao"):
                tag = "alerta"
                n_alerta += 1
            elif (http_st and int(http_st) >= 400) or status in ("falhou", "consulta_recusada", "escopo_insuficiente", "modulo_inativo", "empresa_inativa"):
                tag = "erro"
                n_erro += 1
            elif status in ("ok", "concluido", "criado", "atualizado", "recebido", "inativado (lógico)", "inativacao_confirmada"):
                tag = "ok"
                n_ok += 1
            valores = [
                k.data_hora_local(h.get("em") or ""),
                op_rot,
                cad_rot,
                h.get("recurso_rest") or "",
                (h.get("lote_id") or "")[:16],
                "" if http_st is None else str(http_st),
                status,
                "" if h.get("recebidas") is None else str(h.get("recebidas")),
                "" if h.get("novas") is None else str(h.get("novas")),
                "" if h.get("atualizadas") is None else str(h.get("atualizadas")),
                "" if h.get("com_erro") is None else str(h.get("com_erro")),
            ]
            self.hist.insert("", "end", iid=str(i), values=valores, tags=(tag,) if tag else ())
        total = len(self._historico_atual)
        self.lbl_log_resumo.config(text=f"{total} registro(s)  ·  {n_ok} OK  ·  {n_alerta} alerta(s)  ·  {n_erro} erro(s)")
        self._atualizar_detalhe_hist()
        return True

    def _exportar_historico_txt(self) -> None:
        if not self._listar_hist(mostrar_aviso_data=True):
            return
        if not self._historico_atual:
            messagebox.showinfo("Exportar TXT", "Não há registros no log com os filtros atuais para exportar.")
            return
        data_hoje = datetime.now().strftime("%Y-%m-%d")
        arq = filedialog.asksaveasfilename(
            title="Exportar log para TXT",
            defaultextension=".txt",
            filetypes=[("Arquivo de texto", "*.txt")],
            initialfile=f"log-simulador-{data_hoje}.txt",
        )
        if not arq:
            return
        segredos: list[str] = []
        chave_atual = self.var_chave.get().strip() if hasattr(self, "var_chave") else ""
        if chave_atual:
            segredos.append(chave_atual)
        chave_salva = config.ler_chave(self.empresa.conector_id) or ""
        if chave_salva:
            segredos.append(chave_salva)
        conteudo = formatar_historico_txt(
            self._historico_atual,
            versao_simulador=VERSAO_SIMULADOR,
            filtro_operacao=self.var_filtro_op.get() if hasattr(self, "var_filtro_op") else "Todas",
            filtro_data_de=self.var_data_de.get().strip() if hasattr(self, "var_data_de") else "",
            filtro_data_ate=self.var_data_ate.get().strip() if hasattr(self, "var_data_ate") else "",
            filtro_busca=self.var_busca_hist.get().strip() if hasattr(self, "var_busca_hist") else "",
            obter_erros_linha=self.banco.erros,
            rotulos_operacao=ROTULO_OPERACAO,
            rotulos_cadastro={**k.ROTULOS_RECURSOS_REST, **k.ROTULOS},
            chaves_sensiveis=segredos,
        )
        Path(arq).write_text(conteudo, encoding="utf-8")
        self._log(f"Log exportado ({len(self._historico_atual)} registro(s)) para {Path(arq).name}.")
        messagebox.showinfo("Exportar TXT", f"{len(self._historico_atual)} registro(s) exportado(s) para:\n{arq}")

    def _item_hist_selecionado(self) -> dict | None:
        sel = self.hist.selection()
        if not sel:
            return None
        idx = int(sel[0])
        return self._historico_atual[idx] if 0 <= idx < len(self._historico_atual) else None

    def _atualizar_detalhe_hist(self) -> None:
        if not hasattr(self, "grade_erros"):
            return
        self.grade_erros.delete(*self.grade_erros.get_children())
        item = self._item_hist_selecionado()
        if not item:
            if self.lbl_hist_detalhe.winfo_manager() == "pack":
                self.lbl_hist_detalhe.pack_forget()
            self.bt_confirmar_inativacao.state(["disabled"])
            return
        status = str(item.get("status") or "")
        self.bt_confirmar_inativacao.state(["!disabled"] if status == "aguardando_confirmacao" else ["disabled"])
        detalhe = (item.get("detalhe") or "").strip()
        if detalhe:
            self.lbl_hist_detalhe.config(text=detalhe[:180])
            if self.lbl_hist_detalhe.winfo_manager() != "pack":
                self.lbl_hist_detalhe.pack(anchor="w", pady=(0, 4), before=self._wrap_erros)
        elif self.lbl_hist_detalhe.winfo_manager() == "pack":
            self.lbl_hist_detalhe.pack_forget()
        lote_id = item.get("lote_id") or ""
        if lote_id:
            for e in self.banco.erros(lote_id)[:100]:
                self.grade_erros.insert(
                    "", "end",
                    values=(e.get("external_id") or "", e.get("campo") or "", e.get("codigo") or "", e.get("mensagem") or ""),
                )

    def _ver_erros(self, _e) -> None:
        item = self._item_hist_selecionado()
        if not item:
            return
        lote = item.get("lote_id") or ""
        erros = self.banco.erros(lote) if lote else []
        if erros:
            txt = "\n".join(f"{e['external_id']} · {e['campo']} · {e['codigo']} · {e['mensagem']}" for e in erros[:100])
        else:
            txt = item.get("detalhe") or "Sem erros por linha."
        messagebox.showinfo(f"Detalhes · {lote[:12] or item.get('status')}", txt)

    def _confirmar_inativacao(self) -> None:
        item = self._item_hist_selecionado()
        if not item or item.get("status") != "aguardando_confirmacao":
            return
        lote_id = str(item.get("lote_id") or "")
        cadastro = str(item.get("cadastro") or "")
        token = simpledialog.askstring(
            "Confirmar inativação (trava 30%)",
            f"Lote {lote_id[:12]} em aguardando_confirmacao.\nInforme o token X-Macuxi-Confirmar-Inativacao emitido pelo ERP:",
            show="•",
        )
        if not token or not token.strip():
            return
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return

        def rodar() -> None:
            try:
                with Banco(self.banco.caminho, inicializar=False) as banco_bg:
                    sinc = Sincronizador(banco_bg, cli, aviso=self.fila.put, ao_erro_403=self._enfileirar_403)
                    sinc.confirmar_inativacao_lote(lote_id, cadastro, token.strip())
            except (ErroRede, ErroModoApi) as e:
                self.fila.put(("log_erro", str(e)))
        self._em_fundo(rodar)

    # ------------------------------------------------------------------------------------------------------- Log da sessão e fila
    def _log(self, msg: str, erro: bool = False) -> None:
        self.txt.config(state="normal")
        linha = f"{datetime.now():%d/%m %H:%M:%S}  {msg}\n"
        if erro:
            self.txt.insert("end", linha, ("erro",))
        else:
            self.txt.insert("end", linha)
        self.txt.see("end")
        self.txt.config(state="disabled")

    def _ler_fila(self) -> None:
        mudou_hist = False
        mudou_dados = False
        while not self.fila.empty():
            evento = self.fila.get()
            if isinstance(evento, tuple) and len(evento) == 2:
                tipo, dado = evento
                if tipo == "estado":
                    self._atualizar_estado_execucao()
                elif tipo == "sinal" and isinstance(dado, tuple) and len(dado) == 2:
                    self._sinal_status = (bool(dado[0]), str(dado[1]))
                    self._listar_endpoints()
                elif tipo == "pendencias_txt" and isinstance(dado, tuple) and len(dado) == 2:
                    self.lbl_pendencias.config(text=str(dado[0]), fg=str(dado[1]))
                elif tipo == "dados_atualizados":
                    mudou_dados = True
                    mudou_hist = True
                elif tipo == "log_erro":
                    self._log(str(dado), erro=True)
                    mudou_hist = True
                elif tipo == "erro_403" and isinstance(dado, ErroAmigavel):
                    self._mostrar_erro_403(dado)
                    mudou_hist = True
                elif tipo == "saude" and isinstance(dado, dict):
                    self._mostrar_saude_servidor(dado)
                elif tipo == "status_empresa" and isinstance(dado, tuple) and len(dado) == 2:
                    self._mostrar_status_empresa(str(dado[0]), nivel=str(dado[1]))
                elif tipo == "permissoes" and isinstance(dado, dict):
                    self._atualizar_status_permissoes(dado)
                elif tipo == "recebidos":
                    mudou_hist = True
                    mudou_dados = True
                elif tipo == "endpoint_res" and isinstance(dado, ResultadoSimulacaoEndpoint):
                    self._registrar_resultado_ep_ui(dado)
                    mudou_hist = True
                else:
                    self._log(str(dado))
                    mudou_hist = True
            else:
                self._log(str(evento))
                mudou_hist = True
        if mudou_hist:
            self._listar_hist()
        if mudou_dados:
            self._atualizar_resumo_base_local()
            if self._modo_painel_dir == "dados":
                self._listar_dados()
        self.after(300, self._ler_fila)


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
