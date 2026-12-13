"""Tela do Macuxi ERP · Simulador do banco do cliente (Tkinter, sem dependência além do Python).

2 abas (MENOS É MAIS · v1.0.20):
- Empresa: conexão só com Chave da API (sem login de admin), dropdown de empresas salvas localmente,
  dados da empresa puxados automaticamente do ERP (somente leitura), links do ambiente, resumo da base local
  com alerta de base legada e botão Carregar pasta CSV… (com Popup de Conferência dos 8 CSVs).
- Endpoints: barra única de filtros no topo (Recurso, Método, De, Até, Buscar), catálogo REST v1 à esquerda
  com status em tempo real, painel contextual Dados/JSON no topo direito, Log e atividade em tempo real
  (com barra de progresso e erros por linha) no quadrante inferior direito e rodapé único com
  Enviar tudo, Receber tudo, Testar tudo, Ações ▾, Executar este endpoint (contextual), Exportar TXT, Limpar filtros e Parar.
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
from .banco import Banco, formatar_historico_txt, parsear_data_filtro, validar_pasta_csv
from .marca import MACUXI_ERP_LOGO_NEGATIVO_PNG_B64, MACUXI_SIMBOLO_NEGATIVO_PNG_B64


def _fmt_int(valor: int) -> str:
    return f"{int(valor):,}".replace(",", ".")


# Paleta oficial da marca Macuxi (Manual da Marca v1 §3 + Onda 2 / V6)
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
CAMPO_OBRIG_BG = "#FFF8EB"
CAMPO_OBRIG_BORDA = "#A47838"
DESAB_BG = "#EDF0F4"
DESAB_BORDA = "#CBD5E1"
DESAB_TEXTO = "#475569"
SELECAO_OK_FG = "#7FD1A8"
VERDE = "#1D6B4F"
VERDE_BG = "#E2F1EA"
AMBAR = "#7A4F00"
AMBAR_BG = "#FFF1D6"
VERMELHO = "#A8261B"
VERMELHO_BG = "#FDE8E6"

REC_PARA_CAD = {v: c for c, v in k.RECURSO_REST.items()}
REC_PARA_RETORNO = {v: t for t, v in k.TABELA_PARA_RECURSO_RETORNO.items()}
OPCAO_NOVA_EMPRESA = "+ Nova empresa…"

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


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"Macuxi ERP · Simulador v{VERSAO_SIMULADOR}")
        self.geometry("1280x760")
        self.minsize(1020, 620)
        self.configure(bg=PEROLA)

        self.empresa = config.carregar()
        # Interface opera exclusivamente em API REST (/v1)
        self.empresa.modo_api = config.MODO_REST_V1
        self.banco = self._abrir_banco_perfil()
        self.fila: queue.Queue[object] = queue.Queue()
        self._geracao_perfil = 0
        self._contexto_fundo = threading.local()
        self.sinc: Sincronizador | None = None
        self.sinc_receb: SincronizadorRecebimento | None = None
        self.rodando = False
        self.automatico = bool(self.empresa.envio_automatico)
        self._after_auto_id: str | None = None

        self._historico_atual: list[dict] = []
        self._eventos_sessao: list[str] = []
        self._mapa_empresas_salvas: dict[str, dict] = {}
        self._endpoints_filtrados: list[ep.EspecificacaoEndpoint] = []
        self._resultados_endpoints: dict[str, ResultadoSimulacaoEndpoint] = {}
        self._status_recurso: dict[str, tuple[bool, str]] = {}
        self._status_live_endpoint: dict[str, tuple[str, str, str]] = {}
        self._sinal_status: tuple[bool, str] | None = None
        self._endpoint_atual: ep.EspecificacaoEndpoint | None = None
        self._preferencia_painel_dir: str = "dados"
        self._modo_painel_dir: str = "dados"
        self._erro_403_atual: ErroAmigavel | None = None
        self._atividade_atual: dict | None = None

        self._estilo()
        self._montar_cabecalho_marca()

        self.abas = ttk.Notebook(self)
        self.abas.pack(fill="both", expand=True, padx=10, pady=(8, 10))
        self.aba_empresa = ttk.Frame(self.abas, padding=10)
        self.aba_endpoints = ttk.Frame(self.abas, padding=10)
        self.abas.add(self.aba_empresa, text="Empresa")
        self.abas.add(self.aba_endpoints, text="Endpoints")

        self._montar_empresa()
        self._montar_endpoints()
        self._atualizar_cabecalhos_modo()
        self._atualizar_estado_execucao()
        self.abas.select(self.aba_endpoints if self.empresa.empresa_conectada else self.aba_empresa)

        self.after(250, self._ler_fila)
        if all(self.banco.contar(c) == 0 for c in k.ORDEM) and self.empresa.pasta_csv.exists():
            self.after(500, self._importar_pasta)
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

        s.configure(
            "TLabelframe",
            background=BRANCO,
            bordercolor=AZUL_SUAVE,
            lightcolor=AZUL_SUAVE,
            darkcolor=AZUL_SUAVE,
            relief="solid",
            borderwidth=1,
        )
        s.configure("TLabelframe.Label", background=BRANCO, foreground=AZUL_NOITE, font=fonte_bold)
        s.configure("Card.TFrame", background=BRANCO)
        s.configure("Card.TLabel", background=BRANCO, foreground=GRAFITE, font=fonte_base)
        s.configure("CardApoio.TLabel", background=BRANCO, foreground=TEXTO_APOIO, font=fonte_apoio)
        s.configure("Card.TCheckbutton", background=BRANCO, foreground=GRAFITE, font=fonte_base)
        s.map("Card.TCheckbutton", background=[("active", BRANCO)])

        s.configure("TCheckbutton", background=PEROLA, foreground=GRAFITE, font=fonte_base)
        s.map("TCheckbutton", background=[("active", PEROLA)], foreground=[("disabled", TEXTO_APOIO)])
        s.configure("TSeparator", background=AZUL_SUAVE)

        s.configure(
            "TEntry",
            fieldbackground=BRANCO,
            foreground=GRAFITE,
            bordercolor=BORDA_CAMPO,
            lightcolor=BORDA_CAMPO,
            darkcolor=BORDA_CAMPO,
            padding=(6, 4),
        )
        s.map(
            "TEntry",
            bordercolor=[("focus", AZUL_NOITE), ("disabled", DESAB_BORDA)],
            fieldbackground=[("disabled", DESAB_BG)],
            foreground=[("disabled", DESAB_TEXTO)],
        )
        s.configure(
            "Obrigatorio.TEntry",
            fieldbackground=CAMPO_OBRIG_BG,
            foreground=GRAFITE,
            bordercolor=CAMPO_OBRIG_BORDA,
            lightcolor=CAMPO_OBRIG_BORDA,
            darkcolor=CAMPO_OBRIG_BORDA,
            padding=(6, 4),
        )
        s.map(
            "Obrigatorio.TEntry",
            bordercolor=[("focus", AZUL_NOITE), ("disabled", DESAB_BORDA)],
            lightcolor=[("focus", AZUL_NOITE), ("disabled", DESAB_BORDA)],
            darkcolor=[("focus", AZUL_NOITE), ("disabled", DESAB_BORDA)],
            fieldbackground=[("disabled", DESAB_BG)],
            foreground=[("disabled", DESAB_TEXTO)],
        )
        s.configure(
            "ObrigatorioMono.TEntry",
            fieldbackground=CAMPO_OBRIG_BG,
            foreground=GRAFITE,
            bordercolor=CAMPO_OBRIG_BORDA,
            lightcolor=CAMPO_OBRIG_BORDA,
            darkcolor=CAMPO_OBRIG_BORDA,
            font=("Consolas", 9),
            padding=(6, 4),
        )
        s.map(
            "ObrigatorioMono.TEntry",
            bordercolor=[("focus", AZUL_NOITE), ("disabled", DESAB_BORDA)],
            lightcolor=[("focus", AZUL_NOITE), ("disabled", DESAB_BORDA)],
            darkcolor=[("focus", AZUL_NOITE), ("disabled", DESAB_BORDA)],
            fieldbackground=[("disabled", DESAB_BG)],
            foreground=[("disabled", DESAB_TEXTO)],
        )
        s.configure(
            "TCombobox",
            fieldbackground=BRANCO,
            background=NEVOA,
            foreground=GRAFITE,
            bordercolor=BORDA_CAMPO,
            arrowcolor=GRAFITE,
            padding=(6, 4),
        )
        s.map(
            "TCombobox",
            fieldbackground=[("readonly", BRANCO), ("disabled", DESAB_BG)],
            foreground=[("disabled", DESAB_TEXTO)],
            bordercolor=[("focus", AZUL_NOITE), ("disabled", DESAB_BORDA)],
        )

        s.configure(
            "TButton",
            background=BRANCO,
            foreground=GRAFITE,
            bordercolor=BORDA_CAMPO,
            lightcolor=BORDA_CAMPO,
            darkcolor=BORDA_CAMPO,
            focuscolor=AZUL_NOITE,
            padding=(9, 5),
            font=fonte_base,
        )
        s.map(
            "TButton",
            background=[("disabled", DESAB_BG), ("active", NEVOA)],
            foreground=[("disabled", DESAB_TEXTO)],
            bordercolor=[("disabled", DESAB_BORDA)],
            lightcolor=[("disabled", DESAB_BORDA)],
            darkcolor=[("disabled", DESAB_BORDA)],
        )

        s.configure(
            "Primary.TButton",
            background=AZUL_NOITE,
            foreground=BRANCO,
            bordercolor=AZUL_NOITE,
            lightcolor=AZUL_NOITE,
            darkcolor=AZUL_NOITE,
            focuscolor=SOL_CLARO,
            padding=(12, 5),
            font=fonte_bold,
        )
        s.map(
            "Primary.TButton",
            background=[("disabled", DESAB_BG), ("active", GRAFITE_HOVER)],
            foreground=[("disabled", DESAB_TEXTO), ("active", BRANCO)],
            bordercolor=[("disabled", DESAB_BORDA), ("active", GRAFITE_HOVER)],
            lightcolor=[("disabled", DESAB_BORDA), ("active", GRAFITE_HOVER)],
            darkcolor=[("disabled", DESAB_BORDA), ("active", GRAFITE_HOVER)],
        )

        s.configure(
            "Danger.TButton",
            background=BRANCO,
            foreground=VERMELHO,
            bordercolor=VERMELHO,
            lightcolor=VERMELHO,
            darkcolor=VERMELHO,
            focuscolor=VERMELHO,
            padding=(9, 5),
            font=fonte_base,
        )
        s.map(
            "Danger.TButton",
            background=[("disabled", DESAB_BG), ("active", VERMELHO_BG)],
            foreground=[("disabled", DESAB_TEXTO), ("active", VERMELHO)],
            bordercolor=[("disabled", DESAB_BORDA), ("active", VERMELHO)],
            lightcolor=[("disabled", DESAB_BORDA), ("active", VERMELHO)],
            darkcolor=[("disabled", DESAB_BORDA), ("active", VERMELHO)],
        )

        s.configure("TNotebook", background=PEROLA, bordercolor=AZUL_SUAVE, tabmargins=(2, 2, 2, 0))
        s.configure("TNotebook.Tab", background=NEVOA, foreground=TEXTO_SEC, bordercolor=AZUL_SUAVE, padding=(16, 6), font=fonte_base)
        s.map(
            "TNotebook.Tab",
            background=[("selected", BRANCO), ("active", BRANCO)],
            foreground=[("selected", AZUL_NOITE)],
            font=[("selected", fonte_bold)],
        )

        s.configure("Treeview", background=BRANCO, fieldbackground=BRANCO, foreground=GRAFITE, bordercolor=AZUL_SUAVE, rowheight=24, font=fonte_base)
        s.configure("Treeview.Heading", background=NEVOA, foreground=GRAFITE, bordercolor=AZUL_SUAVE, relief="flat", padding=(4, 5), font=("Segoe UI", 9, "bold"))
        s.map("Treeview.Heading", background=[("active", AZUL_SUAVE)])
        s.map("Treeview", background=[("selected", AZUL_NOITE)], foreground=[("selected", BRANCO)])
        s.configure("TScrollbar", background=NEVOA, troughcolor=PEROLA, bordercolor=AZUL_SUAVE, arrowcolor=TEXTO_SEC)
        s.configure(
            "Macuxi.Horizontal.TProgressbar",
            background=AZUL_NOITE,
            troughcolor=NEVOA,
            bordercolor=AZUL_SUAVE,
            lightcolor=AZUL_NOITE,
            darkcolor=AZUL_NOITE,
            thickness=8,
        )

    def _configurar_tags_contraste_treeview(self, tv: ttk.Treeview, *, fonte_ativo: tuple = ("Segoe UI", 10, "bold")) -> None:
        """Garante contraste >= 7:1 nas linhas selecionadas (#7FD1A8 / #FFFFFF sobre #1E3350)."""
        tv.tag_configure("ok", foreground=VERDE)
        tv.tag_configure("ok_sel", foreground=SELECAO_OK_FG)
        tv.tag_configure("erro", foreground=VERMELHO)
        tv.tag_configure("erro_sel", foreground=BRANCO)
        tv.tag_configure("alerta", foreground=AMBAR)
        tv.tag_configure("alerta_sel", foreground=BRANCO)
        tv.tag_configure("ativo", foreground=AZUL_NOITE, font=fonte_ativo)
        tv.tag_configure("ativo_sel", foreground=BRANCO, font=fonte_ativo)
        tv.bind("<<TreeviewSelect>>", lambda _e, tree=tv: self._atualizar_tags_selecao_treeview(tree), add="+")

    @staticmethod
    def _atualizar_tags_selecao_treeview(tv: ttk.Treeview) -> None:
        sel = set(tv.selection())
        base_para_sel = {"ok": "ok_sel", "erro": "erro_sel", "alerta": "alerta_sel", "ativo": "ativo_sel"}
        sel_para_base = {v: k_tag for k_tag, v in base_para_sel.items()}
        for iid in tv.get_children(""):
            tags_atuais = tuple(tv.item(iid, "tags") or ())
            if not tags_atuais:
                continue
            if iid in sel:
                novas = tuple(base_para_sel.get(t, t) for t in tags_atuais)
            else:
                novas = tuple(sel_para_base.get(t, t) for t in tags_atuais)
            if novas != tags_atuais:
                tv.item(iid, tags=novas)

    def _rotulo_obrigatorio(
        self,
        parent,
        texto: str,
        *,
        style_frame: str = "Card.TFrame",
        style_lbl: str = "Card.TLabel",
        bg: str = BRANCO,
        registrar_ast: list[tk.Label] | None = None,
    ) -> ttk.Frame:
        box = ttk.Frame(parent, style=style_frame)
        ttk.Label(box, text=texto, style=style_lbl).pack(side="left")
        ast = tk.Label(
            box,
            text="*",
            bg=bg,
            fg=VERMELHO,
            font=("Segoe UI", 10, "bold"),
            bd=0,
            padx=1,
        )
        ast.pack(side="left")
        if registrar_ast is not None:
            registrar_ast.append(ast)
        return box

    def _montar_cabecalho_marca(self) -> None:
        faixa = tk.Frame(self, bg=AZUL_NOITE, height=48)
        faixa.pack(fill="x", side="top")
        faixa.pack_propagate(False)
        self.faixa_cabecalho_marca = faixa

        esq = tk.Frame(faixa, bg=AZUL_NOITE)
        esq.pack(side="left", padx=14, pady=8)
        self._img_logo_macuxi_erp = None
        self._img_simbolo_macuxi = None
        try:
            self._img_logo_macuxi_erp = tk.PhotoImage(master=self, data=MACUXI_ERP_LOGO_NEGATIVO_PNG_B64)
            self._img_simbolo_macuxi = self._img_logo_macuxi_erp
        except tk.TclError:
            try:
                self._img_simbolo_macuxi = tk.PhotoImage(master=self, data=MACUXI_SIMBOLO_NEGATIVO_PNG_B64)
            except tk.TclError:
                self._img_simbolo_macuxi = None

        if self._img_logo_macuxi_erp is not None:
            self.lbl_marca_titulo = tk.Label(
                esq,
                image=self._img_logo_macuxi_erp,
                text="Macuxi ERP · Simulador",
                bg=AZUL_NOITE,
                fg=BRANCO,
                bd=0,
            )
            self.lbl_marca_titulo.pack(side="left", padx=(0, 28))
        else:
            if self._img_simbolo_macuxi is not None:
                tk.Label(esq, image=self._img_simbolo_macuxi, bg=AZUL_NOITE, bd=0).pack(side="left", padx=(0, 10))
            self.lbl_marca_titulo = tk.Label(
                esq, text="Macuxi ERP · Simulador", bg=AZUL_NOITE, fg=BRANCO, font=("Segoe UI", 12, "bold")
            )
            self.lbl_marca_titulo.pack(side="left", padx=(0, 28))

        self.lbl_marca_subtitulo = tk.Label(
            esq, text="Simulador · Banco local do cliente", bg=AZUL_NOITE, fg=TEXTO_FAIXA, font=("Segoe UI", 9)
        )
        self.lbl_marca_subtitulo.pack(side="left", pady=(2, 0))

        dir_ = tk.Frame(faixa, bg=AZUL_NOITE)
        dir_.pack(side="right", padx=14, pady=8)
        self.lbl_modo_badge = tk.Label(dir_, text="", bg=AZUL_NOITE, fg=TEXTO_FAIXA, font=("Segoe UI", 9))
        self.lbl_modo_badge.pack(side="left", padx=(0, 12))
        tk.Label(
            dir_, text=f"v{VERSAO_SIMULADOR}", bg=GRAFITE_HOVER, fg=TEXTO_FAIXA, font=("Segoe UI", 9, "bold"), padx=8, pady=2
        ).pack(side="left")
        tk.Frame(self, bg=AZUL_SUAVE, height=1).pack(fill="x", side="top")

    # ------------------------------------------------------------------------------------------------------- Aba 1: Empresa
    def _perfil_ativo_id(self) -> str:
        con = self.vars["conector_id"].get().strip() if hasattr(self, "vars") and "conector_id" in self.vars else self.empresa.conector_id
        url = self.vars["erp_url"].get().strip() if hasattr(self, "vars") and "erp_url" in self.vars else self.empresa.erp_url
        return config.chave_perfil_empresa(url, con, self.empresa.cnpj)

    def _ler_chave_ativa(self, conector_id: str | None = None) -> str:
        if conector_id and conector_id != self.empresa.conector_id:
            return ""
        chave = config.ler_chave(config.chave_banco_perfil(self.empresa))
        if not chave and self.empresa.empresa_conectada and self.empresa.cnpj:
            chave = config.ler_chave(config.chave_perfil_empresa(
                self.empresa.erp_url, self.empresa.conector_id, self.empresa.cnpj,
            ))
        return chave

    def _abrir_banco_perfil(self, rascunho: Path | None = None) -> Banco:
        return Banco.abrir_perfil(
            config.pasta_dados(), config.chave_banco_perfil(self.empresa),
            config.destino_legado_atribuivel(self.empresa), rascunho=rascunho,
        )

    def _trocar_banco_perfil(self, rascunho: Path | None = None) -> None:
        self._geracao_perfil += 1
        if Path(self.banco.caminho).parent.name != config.chave_banco_perfil(self.empresa):
            anterior = self.banco
            self.banco = self._abrir_banco_perfil(rascunho)
            anterior.close()
        self._eventos_sessao.clear()
        self.lbl_live_status.config(text="Perfil alterado.")
        self.lbl_pendencias.config(text="Pendências: —", fg=TEXTO_APOIO)
        self._limpar_resultados_endpoints()
        self._atualizar_resumo_base_local()
        self._listar_dados()

    def _campo_ro(self, parent, width: int | None = None, fonte: tuple = ("Segoe UI", 10), fg: str = GRAFITE) -> tk.Label:
        opts: dict[str, object] = {
            "text": "",
            "bg": NEVOA,
            "fg": fg,
            "font": fonte,
            "anchor": "w",
            "padx": 8,
            "pady": 4,
            "relief": "flat",
            "highlightthickness": 1,
            "highlightbackground": AZUL_SUAVE,
        }
        if width is not None:
            opts["width"] = width
        return tk.Label(parent, **opts)

    def _montar_empresa(self) -> None:
        f = self.aba_empresa

        # Rodapé único ancorado primeiro — botões juntos (principal à esquerda, secundário ao lado, destrutivos à direita do grupo)
        self.rodape_empresa = ttk.Frame(f)
        self.rodape_empresa.pack(side="bottom", fill="x", pady=(10, 0))
        self.bt_salvar_emp = ttk.Button(
            self.rodape_empresa, text="Salvar e conectar", style="Primary.TButton", command=self._salvar_empresa
        )
        self.bt_salvar_emp.pack(side="left")
        self.bt_carregar_csv = ttk.Button(
            self.rodape_empresa, text="Carregar pasta CSV…", command=self._carregar_pasta_csv
        )
        self.bt_carregar_csv.pack(side="left", padx=(6, 0))
        self.bt_reiniciar_sinc = ttk.Button(
            self.rodape_empresa, text="Reiniciar sincronização", style="Danger.TButton", command=self._reiniciar_sincronizacao
        )
        self.bt_reiniciar_sinc.pack(side="left", padx=(6, 0))
        self.bt_limpar_chave = ttk.Button(
            self.rodape_empresa, text="Limpar chave", style="Danger.TButton", command=self._limpar_chave
        )
        self.bt_limpar_chave.pack(side="left", padx=(6, 0))

        # Faixa condicional de feedback ao salvar/conectar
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

        esq = ttk.LabelFrame(self.colunas_emp, text="Conexão com o ERP e pasta CSV", padding=12)
        esq.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        esq.columnconfigure(1, weight=1)

        dir_ = ttk.LabelFrame(self.colunas_emp, text="Empresa conectada", padding=12)
        dir_.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        dir_.columnconfigure(1, weight=1)

        # --- Card esquerdo: Conexão (somente API REST /v1, só Chave da API + Pasta CSV) ---
        self.vars: dict[str, tk.StringVar] = {}
        self._asteriscos_obrigatorios_empresa: list[tk.Label] = []

        ttk.Label(esq, text="Empresa salva", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 10))
        self.var_empresa_salva = tk.StringVar()
        self.cb_empresas_salvas = ttk.Combobox(esq, textvariable=self.var_empresa_salva, state="readonly")
        self.cb_empresas_salvas.grid(row=0, column=1, sticky="ew", pady=4)
        self.cb_empresas_salvas.bind("<<ComboboxSelected>>", lambda _e: self._ao_selecionar_empresa_salva())

        self.ent_erp_url = self._campo(esq, 1, "erp_url", "Endereço do ERP", obrigatorio=True)
        self.vars["erp_url"].trace_add("write", lambda *_a: self._atualizar_cabecalhos_modo())

        self._rotulo_obrigatorio(
            esq, "Conector", registrar_ast=self._asteriscos_obrigatorios_empresa
        ).grid(row=2, column=0, sticky="w", pady=4, padx=(0, 10))
        linha_con = ttk.Frame(esq, style="Card.TFrame")
        linha_con.grid(row=2, column=1, sticky="ew", pady=4)
        linha_con.columnconfigure(0, weight=1)
        self.vars["conector_id"] = tk.StringVar(value=str(self.empresa.conector_id))
        self.ent_conector = ttk.Entry(linha_con, textvariable=self.vars["conector_id"], width=16, style="Obrigatorio.TEntry")
        self.ent_conector.grid(row=0, column=0, sticky="ew")
        self.ent_conector.bind("<KeyRelease>", lambda _e: self._atualizar_cabecalhos_modo())
        self.var_envio_auto = tk.BooleanVar(value=bool(self.empresa.envio_automatico))
        ttk.Checkbutton(
            linha_con, text="Auto a cada", variable=self.var_envio_auto, style="Card.TCheckbutton"
        ).grid(row=0, column=1, sticky="w", padx=(12, 4))
        self.vars["intervalo_min"] = tk.StringVar(value=str(self.empresa.intervalo_min))
        ttk.Entry(linha_con, textvariable=self.vars["intervalo_min"], width=4).grid(row=0, column=2, sticky="w")
        ttk.Label(linha_con, text="min", style="Card.TLabel").grid(row=0, column=3, sticky="w", padx=(4, 0))

        self._rotulo_obrigatorio(
            esq, "Chave da API", registrar_ast=self._asteriscos_obrigatorios_empresa
        ).grid(row=3, column=0, sticky="w", pady=4, padx=(0, 10))
        linha_chave = ttk.Frame(esq, style="Card.TFrame")
        linha_chave.grid(row=3, column=1, sticky="ew", pady=4)
        linha_chave.columnconfigure(0, weight=1)
        self.var_chave = tk.StringVar()
        self.ent_chave = ttk.Entry(linha_chave, textvariable=self.var_chave, show="•", style="Obrigatorio.TEntry")
        self.ent_chave.grid(row=0, column=0, sticky="ew")
        self.lbl_chave = ttk.Label(
            linha_chave, text="", background=BRANCO, foreground=VERDE, font=("Consolas", 9, "bold")
        )
        self.lbl_chave.grid(row=0, column=1, sticky="e", padx=(10, 0))
        ttk.Label(
            esq, text="Em branco mantém a chave salva.", style="CardApoio.TLabel"
        ).grid(row=4, column=1, sticky="w", pady=(0, 2))

        self._rotulo_obrigatorio(
            esq, "Pasta dos CSV", registrar_ast=self._asteriscos_obrigatorios_empresa
        ).grid(row=5, column=0, sticky="w", pady=4, padx=(0, 10))
        self.vars["pasta_mockup"] = tk.StringVar(value=str(self.empresa.pasta_mockup))
        self.ent_pasta_csv = ttk.Entry(esq, textvariable=self.vars["pasta_mockup"], style="ObrigatorioMono.TEntry")
        self.ent_pasta_csv.grid(row=5, column=1, sticky="ew", pady=4)
        self._campos_obrigatorios_empresa = [
            self.ent_erp_url,
            self.ent_conector,
            self.ent_chave,
            self.ent_pasta_csv,
        ]

        # --- Card direito: Empresa conectada (puxada automaticamente do ERP, somente leitura) ---
        ttk.Label(dir_, text="Razão social", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=4, padx=(0, 10))
        self.lbl_emp_razao = self._campo_ro(dir_, fonte=("Segoe UI", 10, "bold"))
        self.lbl_emp_razao.grid(row=0, column=1, sticky="ew", pady=4)

        ttk.Label(dir_, text="Nome fantasia", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=4, padx=(0, 10))
        self.lbl_emp_fantasia = self._campo_ro(dir_)
        self.lbl_emp_fantasia.grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Label(dir_, text="CNPJ", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=4, padx=(0, 10))
        linha_cnpj = ttk.Frame(dir_, style="Card.TFrame")
        linha_cnpj.grid(row=2, column=1, sticky="ew", pady=4)
        linha_cnpj.columnconfigure(0, weight=1)
        self.lbl_emp_cnpj = self._campo_ro(linha_cnpj)
        self.lbl_emp_cnpj.grid(row=0, column=0, sticky="ew")
        ttk.Label(linha_cnpj, text="UF", style="Card.TLabel").grid(row=0, column=1, sticky="w", padx=(12, 6))
        self.lbl_emp_uf = self._campo_ro(linha_cnpj, width=4)
        self.lbl_emp_uf.grid(row=0, column=2, sticky="e")

        ttk.Label(dir_, text="Cidade", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=4, padx=(0, 10))
        linha_cid = ttk.Frame(dir_, style="Card.TFrame")
        linha_cid.grid(row=3, column=1, sticky="ew", pady=4)
        linha_cid.columnconfigure(0, weight=1)
        self.lbl_emp_cidade = self._campo_ro(linha_cid)
        self.lbl_emp_cidade.grid(row=0, column=0, sticky="ew")
        ttk.Label(linha_cid, text="Filiais no ERP", style="Card.TLabel").grid(row=0, column=1, sticky="w", padx=(12, 6))
        self.lbl_emp_filiais = self._campo_ro(linha_cid, width=5)
        self.lbl_emp_filiais.grid(row=0, column=2, sticky="e")

        ttk.Label(dir_, text="Domínio", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=4, padx=(0, 10))
        self.lbl_dominio_emp = self._campo_ro(dir_, fonte=("Consolas", 9, "bold"), fg=AZUL_NOITE)
        self.lbl_dominio_emp.grid(row=4, column=1, sticky="ew", pady=4)

        self.lbl_emp_origem = ttk.Label(dir_, text="", style="CardApoio.TLabel")
        self.lbl_emp_origem.grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self._atualizar_rotulo_chave()
        self._atualizar_combo_empresas_salvas()
        self._atualizar_campos_empresa_erp()

        # Bloco full-width 1: Links do ambiente em linha única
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

        # Bloco full-width 2: Resumo da base local e alerta de base legada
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

    def _atualizar_combo_empresas_salvas(self) -> None:
        if not hasattr(self, "cb_empresas_salvas"):
            return
        self._mapa_empresas_salvas.clear()
        opcoes: list[str] = []
        ativo_id = config.chave_banco_perfil(self.empresa)
        selecionado = ""
        for item in self.empresa.empresas_salvas or []:
            if not isinstance(item, dict):
                continue
            rot = config.rotulo_empresa_salva(item)
            if rot in self._mapa_empresas_salvas:
                rot = f"{rot} ({item.get('erp_url', '')})"
            self._mapa_empresas_salvas[rot] = item
            opcoes.append(rot)
            if config.chave_perfil_salvo(item) == ativo_id:
                selecionado = rot
        opcoes.append(OPCAO_NOVA_EMPRESA)
        self.cb_empresas_salvas["values"] = opcoes
        if selecionado:
            self.var_empresa_salva.set(selecionado)
        elif opcoes and self.empresa.empresa_conectada and len(opcoes) > 1:
            self.var_empresa_salva.set(opcoes[0])
        else:
            self.var_empresa_salva.set(OPCAO_NOVA_EMPRESA)

    def _atualizar_campos_empresa_erp(self) -> None:
        if not hasattr(self, "lbl_emp_razao"):
            return
        conectada = bool(self.empresa.empresa_conectada or self.empresa.razao_social or self.empresa.cnpj)
        if conectada:
            self.lbl_emp_razao.config(text=self.empresa.razao_social or "—", fg=GRAFITE)
            self.lbl_emp_fantasia.config(text=self.empresa.nome_fantasia or self.empresa.razao_social or "—", fg=GRAFITE)
            self.lbl_emp_cnpj.config(text=config.formatar_cnpj(self.empresa.cnpj) or "—", fg=GRAFITE)
            self.lbl_emp_uf.config(text=self.empresa.uf or "—", fg=GRAFITE)
            self.lbl_emp_cidade.config(text=self.empresa.cidade or "—", fg=GRAFITE)
            fil_txt = str(self.empresa.filiais_erp) if self.empresa.filiais_erp else "—"
            self.lbl_emp_filiais.config(text=fil_txt, fg=GRAFITE)
            sub = self.empresa.subdominio_empresa or config.normalizar_subdominio(
                self.empresa.nome_fantasia or self.empresa.razao_social
            )
            self.lbl_dominio_emp.config(
                text=f"@{config.dominio_empresa(sub, self.empresa.erp_url)}", fg=AZUL_NOITE
            )
            self.lbl_emp_origem.config(
                text="Dados puxados automaticamente do Macuxi ERP pela Chave da API (somente leitura)."
            )
        else:
            self.lbl_emp_razao.config(text="Conecte a Chave da API para carregar do ERP", fg=TEXTO_APOIO)
            self.lbl_emp_fantasia.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_cnpj.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_uf.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_cidade.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_filiais.config(text="—", fg=TEXTO_APOIO)
            self.lbl_dominio_emp.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_origem.config(
                text="Informe o Endereço do ERP e a Chave da API, depois clique em Salvar e conectar."
            )

    def _ao_selecionar_empresa_salva(self) -> None:
        rot = self.var_empresa_salva.get()
        if rot == OPCAO_NOVA_EMPRESA:
            self.empresa.empresa_conectada = False
            self.empresa.razao_social = ""
            self.empresa.nome_fantasia = ""
            self.empresa.cnpj = ""
            self.empresa.cidade = ""
            self.empresa.uf = ""
            self.empresa.subdominio_empresa = ""
            self.empresa.filiais_erp = 0
            self.var_chave.set("")
            config.salvar(self.empresa)
            self._trocar_banco_perfil()
            self._atualizar_campos_empresa_erp()
            self._atualizar_rotulo_chave()
            self._atualizar_cabecalhos_modo()
            self.ent_chave.focus_set()
            return
        item = self._mapa_empresas_salvas.get(rot)
        if not item:
            return
        self.empresa.erp_url = str(item.get("erp_url") or self.empresa.erp_url)
        self.empresa.conector_id = str(item.get("conector_id") or self.empresa.conector_id)
        self.empresa.pasta_mockup = str(item.get("pasta_mockup") or "")
        self.empresa.razao_social = str(item.get("razao_social") or "")
        self.empresa.nome_fantasia = str(item.get("nome_fantasia") or "")
        self.empresa.cnpj = str(item.get("cnpj") or "")
        self.empresa.subdominio_empresa = str(item.get("subdominio_empresa") or "")
        self.empresa.cidade = str(item.get("cidade") or "")
        self.empresa.uf = str(item.get("uf") or "")
        self.empresa.filiais_erp = int(item.get("filiais_erp") or 0)
        self.empresa.empresa_conectada = True

        self.vars["erp_url"].set(self.empresa.erp_url)
        self.vars["conector_id"].set(self.empresa.conector_id)
        self.vars["pasta_mockup"].set(self.empresa.pasta_mockup)
        self.var_chave.set("")
        config.salvar(self.empresa)
        self._trocar_banco_perfil()
        self._atualizar_campos_empresa_erp()
        self._atualizar_rotulo_chave()
        self._atualizar_cabecalhos_modo()
        self._mostrar_status_empresa(
            f"Empresa ativa: {self.empresa.nome_fantasia or self.empresa.razao_social}.", nivel="ok"
        )

    def _aplicar_empresa_erp(self, res_emp: dict) -> None:
        info = res_emp.get("empresa") if isinstance(res_emp, dict) else None
        if not isinstance(info, dict):
            return
        chave_atual = self._ler_chave_ativa()
        chave_anterior = config.chave_banco_perfil(self.empresa)
        caminho_atual = Path(self.banco.caminho)
        rascunho = caminho_atual if not self.empresa.empresa_conectada and caminho_atual.parent.name == chave_anterior else None
        self.empresa.razao_social = str(info.get("razao_social") or self.empresa.razao_social)
        self.empresa.nome_fantasia = str(info.get("nome_fantasia") or self.empresa.nome_fantasia or self.empresa.razao_social)
        self.empresa.cnpj = str(info.get("cnpj") or self.empresa.cnpj)
        self.empresa.cidade = str(info.get("cidade") or self.empresa.cidade)
        self.empresa.uf = str(info.get("uf") or self.empresa.uf)
        self.empresa.subdominio_empresa = str(info.get("subdominio_empresa") or self.empresa.subdominio_empresa)
        self.empresa.filiais_erp = int(info.get("filiais_erp") or res_emp.get("filiais_erp") or 0)
        self.empresa.empresa_conectada = True

        config.registrar_empresa_salva(self.empresa)
        if chave_atual:
            config.gravar_chave(config.chave_banco_perfil(self.empresa), chave_atual)
            if chave_anterior != config.chave_banco_perfil(self.empresa):
                config.remover_chave(chave_anterior)
        config.salvar(self.empresa)
        self._trocar_banco_perfil(rascunho)
        self._sinal_status = (True, "Conectado")
        self._mostrar_status_empresa("Empresa conectada ao Macuxi ERP.", nivel="ok")
        self._atualizar_combo_empresas_salvas()
        self._atualizar_campos_empresa_erp()
        self._atualizar_rotulo_chave()
        self._atualizar_cabecalhos_modo()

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
        chave = self._ler_chave_ativa()
        if chave:
            self.lbl_chave.config(text=f"Salva: {config.prefixo(chave)}", foreground=VERDE)
        else:
            self.lbl_chave.config(text="Sem chave", foreground=AMBAR)

    def _atualizar_resumo_base_local(self) -> None:
        if not hasattr(self, "_lbl_cont_cad"):
            return
        for cad, lbl in self._lbl_cont_cad.items():
            lbl.config(text=_fmt_int(self.banco.contar(cad)))
        avisos_legada = self.banco.detectar_base_legada()
        if avisos_legada:
            self.lbl_resumo_sinc.config(
                text=f"⚠ Base local desatualizada ({'; '.join(avisos_legada)}). Clique em 'Carregar pasta CSV…' para atualizar.",
                foreground=AMBAR,
            )
        elif self.banco.tem_estado_sincronizacao():
            self.lbl_resumo_sinc.config(
                text="Este perfil tem retornos ou lotes de sincronização.",
                foreground=AMBAR,
            )
        elif (config.pasta_dados() / "banco_cliente.sqlite3").is_file() and not any(
            self.banco.contar(cad) for cad in k.ORDEM
        ):
            self.lbl_resumo_sinc.config(
                text="O banco antigo foi preservado. Consulte a recuperação no LEIA-ME antes de importar.",
                foreground=AMBAR,
            )
        else:
            self.lbl_resumo_sinc.config(
                text="Perfil sem histórico de sincronização.",
                foreground=VERDE,
            )

    def _abrir_link_ambiente(self, chave: str) -> None:
        erp_url = self.vars["erp_url"].get().strip() if hasattr(self, "vars") and "erp_url" in self.vars else self.empresa.erp_url
        url = config.links_ambiente(erp_url).get(chave)
        if url:
            webbrowser.open(url)

    def _campo(self, f, linha: int, nome: str, rotulo: str, *, obrigatorio: bool = False) -> ttk.Entry:
        if obrigatorio:
            self._rotulo_obrigatorio(
                f, rotulo, registrar_ast=getattr(self, "_asteriscos_obrigatorios_empresa", None)
            ).grid(row=linha, column=0, sticky="w", pady=4, padx=(0, 10))
        else:
            ttk.Label(f, text=rotulo, style="Card.TLabel").grid(row=linha, column=0, sticky="w", pady=4, padx=(0, 10))
        v = tk.StringVar(value=str(getattr(self.empresa, nome)))
        self.vars[nome] = v
        ent = ttk.Entry(f, textvariable=v, style="Obrigatorio.TEntry" if obrigatorio else "TEntry")
        ent.grid(row=linha, column=1, sticky="ew", pady=4)
        return ent

    def _atualizar_cabecalhos_modo(self) -> None:
        conector = self.vars["conector_id"].get().strip() if hasattr(self, "vars") and "conector_id" in self.vars else self.empresa.conector_id
        erp_url = self.vars["erp_url"].get().strip() if hasattr(self, "vars") and "erp_url" in self.vars else self.empresa.erp_url
        host = config.host_erp(erp_url)
        if hasattr(self, "_urls_links_ambiente"):
            self._urls_links_ambiente = config.links_ambiente(erp_url)
        if hasattr(self, "lbl_modo_badge"):
            self.lbl_modo_badge.config(text=f"{host}  ·  Conector: {conector or self.empresa.conector_id}")
        if hasattr(self, "lbl_dominio_emp") and (self.empresa.empresa_conectada or self.empresa.subdominio_empresa):
            sub = self.empresa.subdominio_empresa or config.normalizar_subdominio(
                self.empresa.nome_fantasia or self.empresa.razao_social
            )
            self.lbl_dominio_emp.config(text=f"@{config.dominio_empresa(sub, erp_url)}", fg=AZUL_NOITE)

    def _salvar_empresa(self, conectar: bool | None = None) -> None:
        url_anterior = self.empresa.erp_url
        conector_anterior = self.empresa.conector_id
        chave_nova = self.var_chave.get().strip()
        for nome, v in self.vars.items():
            valor = v.get().strip()
            if nome == "intervalo_min":
                try:
                    setattr(self.empresa, nome, max(1, int(valor or 15)))
                except ValueError:
                    setattr(self.empresa, nome, 15)
                    v.set("15")
            else:
                setattr(self.empresa, nome, valor)
        self.empresa.modo_api = config.MODO_REST_V1
        self.empresa.envio_automatico = bool(self.var_envio_auto.get())
        trocou_destino = self.empresa.erp_url != url_anterior or self.empresa.conector_id != conector_anterior
        if trocou_destino or chave_nova:
            self.empresa.empresa_conectada = False
            self.empresa.cnpj = ""
            self._trocar_banco_perfil()
        config.salvar(self.empresa)
        if chave_nova:
            no_cofre = config.gravar_chave(config.chave_banco_perfil(self.empresa), chave_nova)
            self.var_chave.set("")
            if not no_cofre:
                messagebox.showinfo("Chave", "O cofre do sistema não respondeu: a chave vale só até fechar o programa.")
        self._atualizar_rotulo_chave()
        self._atualizar_cabecalhos_modo()
        self._aplicar_config_auto()
        self._atualizar_resumo_base_local()
        self._mostrar_status_empresa("Configurações salvas.", nivel="ok")
        self._log(
            f"Configurações salvas (conector {self.empresa.conector_id} · auto "
            f"{'ligado ' + str(self.empresa.intervalo_min) + 'm' if self.empresa.envio_automatico else 'desligado'})."
        )

        deve_conectar = (not os.environ.get("PYTEST_CURRENT_TEST")) if conectar is None else bool(conectar)
        chave_atual = self._ler_chave_ativa()
        if deve_conectar and chave_atual:
            self._conectar_empresa_erp(chave_atual)

    def _conectar_empresa_erp(self, chave: str) -> None:
        erp_url = self.empresa.erp_url
        conector = self.empresa.conector_id
        cli = ClienteApi(erp_url, conector, chave, modo_api=config.MODO_REST_V1)
        self._mostrar_status_empresa("Conectando ao Macuxi ERP e buscando empresa…", nivel="aviso")

        def rodar() -> None:
            try:
                r_saude = cli.consultar_saude()
                info_saude = resumir_saude(r_saude)
                self._publicar_evento(("saude", info_saude))
                if info_saude["nivel"] == "erro":
                    self._publicar_evento(("status_empresa", (str(info_saude["resumo"]), "erro")))
                    self._publicar_evento(("log_erro", f"Saúde do servidor: {info_saude['resumo']}"))
                    return

                res_emp = cli.consultar_empresa_conectada()
                if not res_emp.get("ok"):
                    erro = res_emp.get("erro")
                    msg = erro.mensagem if erro else "Chave recusada pelo ERP."
                    self._publicar_evento(("sinal", (False, "Recusado")))
                    self._publicar_evento(("status_empresa", (f"{info_saude['resumo']} · {msg}", "erro")))
                    self._publicar_evento(("log_erro", f"Conexão empresa: {msg}"))
                    return

                self._publicar_evento(("sinal", (True, "Conectado")))
                self._publicar_evento(("empresa_erp", res_emp))
                emp = res_emp.get("empresa") or {}
                nome_emp = emp.get("nome_fantasia") or emp.get("razao_social") or conector
                qtd_fil = emp.get("filiais_erp") or 0
                fil_txt = f" · {qtd_fil} filial(is)" if qtd_fil else ""
                self._publicar_evento(
                    ("status_empresa", (f"{info_saude['resumo']} · Empresa conectada: {nome_emp}{fil_txt}", "ok"))
                )
                self._publicar_evento(f"Empresa conectada no ERP: {nome_emp}{fil_txt}.")
            except ErroRede as e:
                self._publicar_evento(("saude", {"nivel": "erro", "resumo": str(e)}))
                self._publicar_evento(("status_empresa", (str(e), "erro")))
                self._publicar_evento(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _carregar_pasta_csv(self, pasta_forcada: str | Path | None = None) -> tk.Toplevel | None:
        if (self.vars["erp_url"].get().strip(), self.vars["conector_id"].get().strip()) != (
            self.empresa.erp_url, self.empresa.conector_id,
        ):
            messagebox.showwarning("Perfil da importação", "Salve o endereço e o conector antes de importar os CSVs.")
            return None
        if pasta_forcada is None:
            inicial = str(self.empresa.pasta_csv) if self.empresa.pasta_csv.exists() else str(config.pasta_programa())
            escolhida = filedialog.askdirectory(title="Selecione a pasta com os 8 arquivos CSV", initialdir=inicial)
            if not escolhida:
                return None
            pasta = Path(escolhida)
        else:
            pasta = Path(pasta_forcada)
        return self._abrir_popup_check_csv(pasta)

    def _abrir_popup_check_csv(self, pasta: Path) -> tk.Toplevel:
        geracao = self._geracao_perfil
        rel = validar_pasta_csv(pasta)

        jan = tk.Toplevel(self)
        jan.title("Conferência da pasta CSV")
        jan.geometry("1020x480")
        jan.minsize(820, 400)
        jan.configure(bg=PEROLA)
        jan.transient(self)
        jan.bind("<Escape>", lambda _e: jan.destroy())

        # Cabeçalho Azul noite Macuxi
        faixa = tk.Frame(jan, bg=AZUL_NOITE, height=44)
        faixa.pack(fill="x", side="top")
        faixa.pack_propagate(False)
        tk.Label(
            faixa, text="Conferência da pasta CSV",
            bg=AZUL_NOITE, fg=BRANCO, font=("Segoe UI", 11, "bold"),
        ).pack(side="left", padx=14)
        tk.Label(
            faixa, text=str(pasta), bg=AZUL_NOITE, fg=TEXTO_FAIXA, font=("Consolas", 9)
        ).pack(side="right", padx=14)

        # Rodapé único ancorado primeiro — botões agrupados juntos à esquerda
        rodape = ttk.Frame(jan)
        rodape.pack(side="bottom", fill="x", padx=12, pady=(0, 12))

        def confirmar() -> None:
            if geracao != self._geracao_perfil:
                jan.destroy()
                return
            self.vars["pasta_mockup"].set(str(pasta))
            self.empresa.pasta_mockup = str(pasta)
            config.salvar(self.empresa)
            res = self.banco.importar_pasta(pasta)
            novas = sum(r.get("novas", 0) for r in res.values())
            alteradas = sum(r.get("alteradas", 0) for r in res.values())
            self._atualizar_resumo_base_local()
            self._listar_dados()
            self._mostrar_status_empresa(
                f"Pasta CSV importada: {_fmt_int(rel['total_validas'])} linhas válidas "
                f"({_fmt_int(novas)} novas, {_fmt_int(alteradas)} alteradas).",
                nivel="ok",
            )
            self._log(
                f"Pasta CSV conferida e importada ({rel['presentes']}/{rel['total_arquivos']} arquivos · "
                f"{novas} novas, {alteradas} alteradas)."
            )
            jan.destroy()
            self.abas.select(self.aba_endpoints)

        def escolher_outra() -> None:
            jan.destroy()
            self._carregar_pasta_csv()

        bt_confirmar = ttk.Button(
            rodape, text="Confirmar e ir para Endpoints", style="Primary.TButton", command=confirmar
        )
        bt_confirmar.pack(side="left")
        if not rel["ok"]:
            bt_confirmar.state(["disabled"])
        ttk.Button(rodape, text="Escolher outra pasta…", command=escolher_outra).pack(side="left", padx=(6, 0))
        ttk.Button(rodape, text="Fechar", command=jan.destroy).pack(side="left", padx=(6, 0))

        corpo = ttk.Frame(jan, padding=12)
        corpo.pack(fill="both", expand=True)

        # Faixa resumo verde ou vermelha
        if rel["ok"]:
            bg_r, fg_r = VERDE_BG, VERDE
            txt_r = (
                f"✔ {rel['presentes']}/{rel['total_arquivos']} arquivos encontrados e validados · "
                f"{_fmt_int(rel['total_validas'])} linhas válidas · 0 erros. Pronto para importar."
            )
        else:
            bg_r, fg_r = VERMELHO_BG, VERMELHO
            txt_r = (
                f"✖ Conferência bloqueada: {rel['presentes']}/{rel['total_arquivos']} arquivos presentes · "
                f"{_fmt_int(rel['total_erros'])} erro(s) encontrado(s). Corrija os arquivos em vermelho antes de prosseguir."
            )
        faixa_r = tk.Frame(corpo, bg=bg_r, highlightbackground=fg_r, highlightthickness=1)
        faixa_r.pack(fill="x", pady=(0, 10))
        tk.Label(
            faixa_r, text=txt_r, bg=bg_r, fg=fg_r, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=6
        ).pack(fill="x")

        wrap = ttk.Frame(corpo)
        wrap.pack(fill="both", expand=True)
        wrap.rowconfigure(0, weight=1)
        wrap.columnconfigure(0, weight=1)

        if rel["ok"]:
            espec_cols = [
                ("arquivo", "Arquivo CSV", 220, 195, "w", True),
                ("rotulo", "Cadastro", 220, 190, "w", True),
                ("status", "Situação", 120, 104, "center", False),
                ("linhas", "Linhas", 100, 86, "e", False),
            ]
        else:
            espec_cols = [
                ("arquivo", "Arquivo CSV", 195, 180, "w", False),
                ("rotulo", "Cadastro", 185, 170, "w", False),
                ("status", "Situação", 104, 94, "center", False),
                ("linhas", "Linhas", 80, 72, "e", False),
                ("validas", "Válidas", 80, 72, "e", False),
                ("erros", "Erros", 70, 62, "e", False),
                ("detalhe", "Detalhe", 270, 210, "w", True),
            ]
        cols = tuple(c[0] for c in espec_cols)
        tv = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse", height=9)
        for col, tit, larg, minw, anc, esticar in espec_cols:
            tv.heading(col, text=tit, anchor=anc)
            tv.column(col, width=larg, minwidth=minw, anchor=anc, stretch=esticar)
        self._configurar_tags_contraste_treeview(tv)
        sy = ttk.Scrollbar(wrap, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=sy.set)
        tv.grid(row=0, column=0, sticky="nsew")
        sy.grid(row=0, column=1, sticky="ns")
        if not rel["ok"]:
            sx = ttk.Scrollbar(wrap, orient="horizontal", command=tv.xview)
            tv.configure(xscrollcommand=sx.set)
            sx.grid(row=1, column=0, sticky="ew")

        for item in rel["arquivos"]:
            st = item["status"]
            st_txt = "✔ OK" if st == "ok" else ("✖ Ausente" if st == "ausente" else "✖ Erro")
            tag = "ok" if st == "ok" else "erro"
            if rel["ok"]:
                vals: tuple[object, ...] = (
                    item["arquivo"],
                    item["rotulo"],
                    st_txt,
                    _fmt_int(item["linhas"]),
                )
            else:
                vals = (
                    item["arquivo"],
                    item["rotulo"],
                    st_txt,
                    _fmt_int(item["linhas"]),
                    _fmt_int(item["validas"]),
                    _fmt_int(item["erros"]),
                    item["detalhe"],
                )
            tv.insert("", "end", iid=item["cadastro"], values=vals, tags=(tag,))

        jan._relatorio_csv = rel  # type: ignore[attr-defined]
        jan._bt_confirmar = bt_confirmar  # type: ignore[attr-defined]
        jan._grade_csv = tv  # type: ignore[attr-defined]
        jan._rodape_csv = rodape  # type: ignore[attr-defined]
        return jan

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
        self._log(f"Sincronização reiniciada ({total} registro(s) limpo(s); 8 cadastros locais mantidos).")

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
            config.remover_chave(config.chave_banco_perfil(self.empresa))
            if self.empresa.cnpj:
                config.remover_chave(self._perfil_ativo_id())
            self.var_chave.set("")
            self._atualizar_rotulo_chave()
            self._mostrar_status_empresa("Chave removida do cofre.", nivel="aviso")
            self._log("Chave removida do cofre.")

    # ------------------------------------------------------------------------------------------------------- Aba 2: Endpoints (Unificada com Log e Tempo real)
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
        rotulo = k.rotulo_coluna(col)
        min_titulo = len(rotulo) * 8 + 26
        if col in ("ativo", "uf"):
            base = 64
        elif col in ("serie", "parcela", "total_parcelas", "crt", "unidade", "conta_como_real"):
            base = 88
        elif col in k.COLUNAS_MOEDA:
            base = 120
        elif col == "sku":
            base = 148
        elif col in ("codigo", "ncm", "cest", "status", "ambiente"):
            base = 118
        elif col in k.COLUNAS_DATA_HORA:
            base = 172
        elif col == "external_id":
            base = 190
        elif col in ("documento", "documento_mascarado", "cnpj", "cpf", "numero", "numero_erp", "telefone"):
            base = 148
        elif any(p in col for p in ("razao_social", "nome", "descricao", "endereco", "logradouro", "arvore_catalogo", "observacao", "chave")):
            base = 220
        else:
            base = 136
        return max(base, min_titulo)

    def _montar_endpoints(self) -> None:
        f = self.aba_endpoints

        # 1) Topo: Barra única de filtros (Catálogo + Log)
        filtros = ttk.Frame(f)
        filtros.pack(side="top", fill="x", pady=(0, 6))
        ttk.Label(filtros, text="Recurso:").pack(side="left")
        opcoes_rec = [self._rotulo_combo_ep_recurso("todos")] + [
            self._rotulo_combo_ep_recurso(r) for r in ep.GRUPOS_ENDPOINTS
        ]
        self.var_ep_recurso = tk.StringVar(value=opcoes_rec[0])
        cb_rec = ttk.Combobox(filtros, textvariable=self.var_ep_recurso, values=opcoes_rec, state="readonly", width=22)
        cb_rec.pack(side="left", padx=(4, 6))
        cb_rec.bind("<<ComboboxSelected>>", lambda _e: self._aplicar_filtros_endpoints())

        ttk.Label(filtros, text="Método:").pack(side="left")
        self.var_ep_metodo = tk.StringVar(value="Todos")
        cb_met = ttk.Combobox(
            filtros, textvariable=self.var_ep_metodo, values=["Todos", "GET", "POST", "PATCH", "PUT", "DELETE"],
            state="readonly", width=8,
        )
        cb_met.pack(side="left", padx=(4, 6))
        cb_met.bind("<<ComboboxSelected>>", lambda _e: self._listar_endpoints())

        ttk.Label(filtros, text="De:").pack(side="left")
        self.var_data_de = tk.StringVar()
        self.ent_data_de = ttk.Entry(filtros, textvariable=self.var_data_de, width=10)
        self.ent_data_de.pack(side="left", padx=(4, 6))
        self.ent_data_de.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        ttk.Label(filtros, text="Até:").pack(side="left")
        self.var_data_ate = tk.StringVar()
        self.ent_data_ate = ttk.Entry(filtros, textvariable=self.var_data_ate, width=10)
        self.ent_data_ate.pack(side="left", padx=(4, 6))
        self.ent_data_ate.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        ttk.Label(filtros, text="Buscar:").pack(side="left")
        self.var_ep_busca = tk.StringVar()
        ent_ep = ttk.Entry(filtros, textvariable=self.var_ep_busca, width=20)
        ent_ep.pack(side="left", padx=(4, 6), fill="x", expand=True)
        ent_ep.bind("<KeyRelease>", lambda _e: self._aplicar_filtros_endpoints())
        ent_ep.bind("<Return>", lambda _e: self._listar_hist(mostrar_aviso_data=True))

        self.lbl_ep_cont = ttk.Label(filtros, text="", style="Sec.TLabel")
        self.lbl_ep_cont.pack(side="right", padx=(6, 0))

        # 2) Rodapé único ancorado ANTES do corpo — botões agrupados juntos (principal à esquerda, destrutivo à direita do grupo)
        self.rodape_ep = ttk.Frame(f)
        self.rodape_ep.pack(side="bottom", fill="x", pady=(6, 0))
        self.bt_enviar = ttk.Button(self.rodape_ep, text="Enviar tudo", style="Primary.TButton", command=self._enviar)
        self.bt_enviar.pack(side="left")
        self.bt_receber = ttk.Button(self.rodape_ep, text="Receber tudo", command=self._receber)
        self.bt_receber.pack(side="left", padx=(6, 0))
        self.bt_testar = ttk.Button(self.rodape_ep, text="Testar tudo", command=self._testar_tudo)
        self.bt_testar.pack(side="left", padx=(6, 0))
        self.bt_acoes = ttk.Button(self.rodape_ep, text="Ações ▾", command=self._abrir_menu_acoes)
        self.bt_acoes.pack(side="left", padx=(6, 0))
        # Contextual: visível apenas no modo JSON (nunca duplicado no menu Ações ▾)
        self.bt_exec_ep = ttk.Button(self.rodape_ep, text="Executar este endpoint", command=self._executar_endpoint_selecionado)
        self.bt_exportar_hist_txt = ttk.Button(self.rodape_ep, text="Exportar TXT", command=self._exportar_historico_txt)
        self.bt_exportar_hist_txt.pack(side="left", padx=(6, 0))
        self.bt_limpar_filtros = ttk.Button(self.rodape_ep, text="Limpar filtros", command=self._limpar_filtros_endpoints)
        self.bt_limpar_filtros.pack(side="left", padx=(6, 0))
        # Contextual: visível apenas quando lote selecionado no Log está em aguardando_confirmacao
        self.bt_confirmar_inativacao = ttk.Button(
            self.rodape_ep, text="Confirmar inativação (30%)", command=self._confirmar_inativacao
        )
        self.bt_parar = ttk.Button(self.rodape_ep, text="Parar", style="Danger.TButton", command=self._parar)
        self.bt_parar.pack(side="left", padx=(6, 0))

        # 3) Opções imediatamente acima do rodapé (sem Zerar banco local)
        opcoes = ttk.Frame(f)
        opcoes.pack(side="bottom", fill="x", pady=(6, 0))
        self.var_carga_completa_bap = tk.BooleanVar(value=False)
        self.chk_carga_completa_bap = ttk.Checkbutton(
            opcoes,
            text="Carga completa (inativa registros antigos no ERP)",
            variable=self.var_carga_completa_bap,
            command=self._ao_alternar_carga_completa,
        )
        self.chk_carga_completa_bap.pack(side="left")
        self.lbl_estado = ttk.Label(opcoes, text="", style="Sec.TLabel")
        self.lbl_estado.pack(side="right")

        # Faixas condicionais no topo (acima do corpo_ep)
        self.faixa_aviso_completa = tk.Frame(f, bg=AMBAR_BG, highlightbackground=AMBAR, highlightthickness=1)
        tk.Label(
            self.faixa_aviso_completa,
            text="⚠ Carga completa ativa: registros fora desta carga serão inativados no ERP (sujeito à trava de 30%).",
            bg=AMBAR_BG, fg=AMBAR, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=4,
        ).pack(fill="x")

        self.faixa_403 = tk.Frame(f, bg=VERMELHO_BG, highlightbackground=VERMELHO, highlightthickness=1)
        self.lbl_403_resumo = tk.Label(
            self.faixa_403, text="", bg=VERMELHO_BG, fg=VERMELHO, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=4
        )
        self.lbl_403_resumo.pack(side="left", fill="x", expand=True)
        tk.Button(
            self.faixa_403, text="×", bg=VERMELHO_BG, fg=VERMELHO, relief="flat", font=("Segoe UI", 10, "bold"),
            command=lambda: self._mostrar_erro_403(None), cursor="hand2", padx=8,
        ).pack(side="right")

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

        # 4) Corpo dividido horizontalmente: 38% Catálogo | 62% (Dados/JSON + Log e tempo real)
        self.corpo_ep = ttk.Frame(f)
        self.corpo_ep.pack(fill="both", expand=True)
        self.corpo_ep.columnconfigure(0, weight=38, uniform="ep_split")
        self.corpo_ep.columnconfigure(1, weight=62, uniform="ep_split")
        self.corpo_ep.rowconfigure(0, weight=1)

        esq = ttk.LabelFrame(self.corpo_ep, text="Catálogo", padding=8)
        esq.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        esq.rowconfigure(0, weight=1)
        esq.columnconfigure(0, weight=1)

        cols_ep = ("metodo", "caminho", "http", "status")
        self.grade_ep = ttk.Treeview(esq, columns=cols_ep, show="headings", selectmode="browse")
        for col, tit, larg, minw, anc in [
            ("metodo", "Método", 68, 64, "center"),
            ("caminho", "Endpoint", 224, 170, "w"),
            ("http", "HTTP", 52, 48, "center"),
            ("status", "Status", 116, 96, "w"),
        ]:
            self.grade_ep.heading(col, text=tit, anchor=anc)
            self.grade_ep.column(col, width=larg, minwidth=minw, anchor=anc, stretch=(col == "caminho"))
        self._configurar_tags_contraste_treeview(self.grade_ep)
        sy_ep = ttk.Scrollbar(esq, orient="vertical", command=self.grade_ep.yview)
        self.grade_ep.configure(yscrollcommand=sy_ep.set)
        self.grade_ep.grid(row=0, column=0, sticky="nsew")
        sy_ep.grid(row=0, column=1, sticky="ns")
        self.grade_ep.bind("<<TreeviewSelect>>", lambda _e: self._ao_selecionar_endpoint(), add="+")

        # Coluna direita empilhada: topo = Dados/JSON (46%), embaixo = Log e atividade em tempo real (54%)
        col_dir = ttk.Frame(self.corpo_ep)
        col_dir.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        col_dir.columnconfigure(0, weight=1)
        col_dir.rowconfigure(0, weight=46)
        col_dir.rowconfigure(1, weight=54)

        self.painel_dir = ttk.LabelFrame(col_dir, text="Dados", padding=8)
        self.painel_dir.grid(row=0, column=0, sticky="nsew", pady=(0, 6))
        self.painel_dir.rowconfigure(0, weight=1)
        self.painel_dir.columnconfigure(0, weight=1)

        # --- Subpainel A: Dados do recurso selecionado ---
        self.frame_dados = ttk.Frame(self.painel_dir, style="Card.TFrame")
        self.frame_dados.rowconfigure(1, weight=1)
        self.frame_dados.columnconfigure(0, weight=1)

        self.topo_d = ttk.Frame(self.frame_dados, style="Card.TFrame")
        self.topo_d.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        ttk.Label(self.topo_d, text="Filtrar:", style="Card.TLabel").pack(side="left")
        self.var_busca_dados = tk.StringVar()
        ent_bd = ttk.Entry(self.topo_d, textvariable=self.var_busca_dados, width=24)
        ent_bd.pack(side="left", padx=(6, 0), fill="x", expand=True)
        ent_bd.bind("<Return>", lambda _e: self._listar_dados())
        ent_bd.bind("<KeyRelease>", lambda _e: self._listar_dados())
        self.lbl_dados_info = ttk.Label(self.topo_d, text="", style="CardApoio.TLabel")

        wrap_d = ttk.Frame(self.frame_dados, style="Card.TFrame")
        wrap_d.grid(row=1, column=0, sticky="nsew")
        wrap_d.rowconfigure(0, weight=1)
        wrap_d.columnconfigure(0, weight=1)
        self.grade_dados = ttk.Treeview(wrap_d, show="headings", selectmode="browse", height=5)
        self._configurar_tags_contraste_treeview(self.grade_dados)
        syd = ttk.Scrollbar(wrap_d, orient="vertical", command=self.grade_dados.yview)
        sxd = ttk.Scrollbar(wrap_d, orient="horizontal", command=self.grade_dados.xview)
        self.grade_dados.configure(yscrollcommand=syd.set, xscrollcommand=sxd.set)
        self.grade_dados.grid(row=0, column=0, sticky="nsew")
        syd.grid(row=0, column=1, sticky="ns")
        sxd.grid(row=1, column=0, sticky="ew")
        self.grade_dados.bind("<Double-1>", lambda _e: self._editar_dado())

        # --- Subpainel B: JSON do endpoint selecionado ---
        self.frame_json = ttk.Frame(self.painel_dir, style="Card.TFrame")
        self.frame_json.columnconfigure(1, weight=1)
        self.frame_json.rowconfigure(4, weight=0)
        self.frame_json.rowconfigure(6, weight=1)

        self.lbl_ep_meta = ttk.Label(self.frame_json, text="", style="CardApoio.TLabel", wraplength=560, justify="left")
        self.lbl_ep_meta.grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))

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

        ttk.Label(self.frame_json, text="Query:", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=2, padx=(0, 8))
        self.var_ep_query = tk.StringVar()
        self.ent_ep_query = ttk.Entry(self.frame_json, textvariable=self.var_ep_query)
        self.ent_ep_query.grid(row=2, column=1, sticky="ew", pady=2)
        self.ent_ep_query.bind("<KeyRelease>", lambda _e: self._atualizar_url_endpoint())

        ttk.Label(self.frame_json, text="URL final:", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=2, padx=(0, 8))
        self.lbl_ep_url = ttk.Label(
            self.frame_json, text="", background=BRANCO, foreground=AZUL_NOITE, font=("Consolas", 9), wraplength=540
        )
        self.lbl_ep_url.grid(row=3, column=1, sticky="w", pady=2)

        self.q_ep_req = ttk.Frame(self.frame_json, style="Card.TFrame")
        self.q_ep_req.grid(row=4, column=0, columnspan=2, sticky="nsew", pady=(4, 2))
        self.q_ep_req.rowconfigure(1, weight=1)
        self.q_ep_req.columnconfigure(0, weight=1)
        ttk.Label(self.q_ep_req, text="Corpo JSON:", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 2))
        self.txt_ep_corpo = tk.Text(
            self.q_ep_req, height=4, wrap="word", font=("Consolas", 9),
            bg=BRANCO, fg=GRAFITE, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=BORDA_CAMPO, highlightcolor=AZUL_NOITE, padx=6, pady=3,
        )
        s_req = ttk.Scrollbar(self.q_ep_req, orient="vertical", command=self.txt_ep_corpo.yview)
        self.txt_ep_corpo.configure(yscrollcommand=s_req.set)
        self.txt_ep_corpo.grid(row=1, column=0, sticky="nsew")
        s_req.grid(row=1, column=1, sticky="ns")

        self.lbl_ep_resp_status = ttk.Label(self.frame_json, text="Resposta:", style="CardApoio.TLabel")
        self.lbl_ep_resp_status.grid(row=5, column=0, columnspan=2, sticky="w", pady=(3, 2))

        q_resp = ttk.Frame(self.frame_json, style="Card.TFrame")
        q_resp.grid(row=6, column=0, columnspan=2, sticky="nsew")
        q_resp.rowconfigure(0, weight=1)
        q_resp.columnconfigure(0, weight=1)
        self.txt_ep_resp = tk.Text(
            q_resp, height=5, wrap="word", state="disabled", font=("Consolas", 9),
            bg=BRANCO, fg=GRAFITE, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=BORDA_CAMPO, highlightcolor=AZUL_NOITE, padx=6, pady=3,
        )
        s_resp = ttk.Scrollbar(q_resp, orient="vertical", command=self.txt_ep_resp.yview)
        self.txt_ep_resp.configure(yscrollcommand=s_resp.set)
        self.txt_ep_resp.grid(row=0, column=0, sticky="nsew")
        s_resp.grid(row=0, column=1, sticky="ns")

        # --- Quadrante inferior direito: Log e atividade em tempo real ---
        self.painel_log = ttk.LabelFrame(col_dir, text="Log e atividade em tempo real", padding=8)
        self.painel_log.grid(row=1, column=0, sticky="nsew")
        self.painel_log.columnconfigure(0, weight=1)
        self.painel_log.rowconfigure(2, weight=1)

        barra_live = ttk.Frame(self.painel_log, style="Card.TFrame")
        barra_live.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        self.lbl_live_status = tk.Label(
            barra_live, text="Pronto para sincronizar", bg=BRANCO, fg=AZUL_NOITE,
            font=("Segoe UI", 9, "bold"), anchor="w",
        )
        self.lbl_live_status.pack(side="left", fill="x", expand=True)
        self.lbl_pendencias = tk.Label(
            barra_live, text="Pendências: —", bg=BRANCO, fg=TEXTO_APOIO, font=("Segoe UI", 9), anchor="e",
        )
        self.lbl_pendencias.pack(side="right", padx=(8, 0))

        self.pb_live = ttk.Progressbar(
            self.painel_log, style="Macuxi.Horizontal.TProgressbar", mode="determinate", maximum=100, value=0
        )
        self.pb_live.grid(row=1, column=0, sticky="ew", pady=(0, 6))

        wrap_h = ttk.Frame(self.painel_log, style="Card.TFrame")
        wrap_h.grid(row=2, column=0, sticky="nsew")
        wrap_h.rowconfigure(0, weight=1)
        wrap_h.columnconfigure(0, weight=1)

        cols_h = ("em", "operacao", "recurso_rest", "http_status", "status", "recebidas", "com_erro")
        self.hist = ttk.Treeview(wrap_h, columns=cols_h, show="headings", selectmode="browse", height=5)
        for col, tit, larg, minw, anc in [
            ("em", "Data/hora", 122, 112, "w"),
            ("operacao", "Operação", 96, 88, "w"),
            ("recurso_rest", "Endpoint", 196, 156, "w"),
            ("http_status", "HTTP", 52, 48, "center"),
            ("status", "Situação", 138, 112, "w"),
            ("recebidas", "Qtd", 58, 50, "e"),
            ("com_erro", "Erros", 54, 48, "e"),
        ]:
            self.hist.heading(col, text=tit, anchor=anc)
            self.hist.column(col, width=larg, minwidth=minw, anchor=anc, stretch=(col == "recurso_rest"))
        self._configurar_tags_contraste_treeview(self.hist, fonte_ativo=("Segoe UI", 9, "bold"))
        sy_h = ttk.Scrollbar(wrap_h, orient="vertical", command=self.hist.yview)
        sx_h = ttk.Scrollbar(wrap_h, orient="horizontal", command=self.hist.xview)
        self.hist.configure(yscrollcommand=sy_h.set, xscrollcommand=sx_h.set)
        self.hist.grid(row=0, column=0, sticky="nsew")
        sy_h.grid(row=0, column=1, sticky="ns")
        sx_h.grid(row=1, column=0, sticky="ew")
        self.hist.bind("<Double-1>", self._ver_erros)
        self.hist.bind("<<TreeviewSelect>>", lambda _e: self._atualizar_detalhe_hist(), add="+")

        # Faixa vermelha condicional para erros da linha selecionada (compacta, sem empurrar rodapé)
        self.faixa_erro_log = tk.Frame(self.painel_log, bg=VERMELHO_BG, highlightbackground=VERMELHO, highlightthickness=1)
        self.lbl_erro_log = tk.Label(
            self.faixa_erro_log, text="", bg=VERMELHO_BG, fg=VERMELHO,
            font=("Segoe UI", 9), anchor="w", padx=8, pady=3,
        )
        self.lbl_erro_log.pack(fill="x")

        self._menu_acoes = tk.Menu(self, tearoff=False, bg=BRANCO, fg=GRAFITE, activebackground=AZUL_NOITE, activeforeground=BRANCO)

        self._listar_endpoints()
        self._listar_hist()

    def _aplicar_filtros_endpoints(self) -> None:
        self._listar_endpoints()
        self._listar_hist(mostrar_aviso_data=False)

    def _limpar_filtros_endpoints(self) -> None:
        self.var_ep_recurso.set(self._rotulo_combo_ep_recurso("todos"))
        self.var_ep_metodo.set("Todos")
        self.var_data_de.set("")
        self.var_data_ate.set("")
        self.var_ep_busca.set("")
        self._aplicar_filtros_endpoints()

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
        """Retorna lista de (rotulo, cmd, habilitado, perigo) do menu Ações ▾ adaptado ao contexto (zero duplicidade)."""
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

        # No modo JSON o botão "Executar este endpoint" já está visível no rodapé: só entra no menu quando em Dados!
        if em_dados:
            itens.append(("Executar este endpoint", self._executar_endpoint_selecionado, spec is not None, False))
        if tem_arq:
            itens.append(("Salvar XML / DANFE…", self._salvar_resposta_binaria_endpoint, True, False))
        itens.append(("Atualizar pendências", self._atualizar_log_e_pendencias, True, False))
        if self._resultados_endpoints or self._status_recurso or self._status_live_endpoint or self._sinal_status:
            itens.append(("Limpar status", self._limpar_resultados_endpoints, True, False))

        if eh_local:
            itens.append(("---", None, False, False))
            itens.append(("Novo registro", self._novo_dado, True, False))
            if em_dados:
                itens.append(("Editar registro", self._editar_dado, True, False))
            itens.append(("Conferir formato", self._conferir_dados, True, False))
            itens.append(("Importar pasta CSV…", self._carregar_pasta_csv, True, False))
            itens.append(("Exportar CSV…", self._exportar_csv, True, False))
            if em_dados:
                itens.append(("---", None, False, False))
                itens.append(("Inativar no ERP", self._inativar_dado, True, True))
                itens.append(("Excluir só local", self._excluir_dado, True, True))
        else:
            itens.append(("---", None, False, False))
            itens.append(("Importar pasta CSV…", self._carregar_pasta_csv, True, False))
            if tipo == "retorno" and em_dados:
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
            if self.faixa_aviso_completa.winfo_manager() != "pack":
                self.faixa_aviso_completa.pack(fill="x", pady=(0, 6), before=self.corpo_ep)
        else:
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
        if not self.rodando:
            self._atividade_atual = None

    def _status_coluna_endpoint(self, spec: ep.EspecificacaoEndpoint) -> tuple[str, str, str]:
        """Retorna (http_txt, status_txt, tag) priorizando tempo real → resultado individual → teste de permissões."""
        if spec.id in self._status_live_endpoint:
            return self._status_live_endpoint[spec.id]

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

    def _aplicar_progresso_live(self, dados: dict) -> None:
        self._atividade_atual = dados
        indice = int(dados.get("indice") or 0)
        total = max(1, int(dados.get("total_cadastros") or 1))
        status = str(dados.get("status") or "")
        texto = str(dados.get("texto") or "")
        endpoint = str(dados.get("endpoint") or "")
        http_st = dados.get("http_status")
        http_txt = str(http_st) if http_st else ""

        pct = int(((indice - (0.5 if status == "enviando" else 0.0)) / total) * 100)
        self.pb_live["value"] = max(2 if status == "enviando" else 0, min(100, pct))

        cor_live = AZUL_NOITE
        prefixo_live = "↻"
        status_ep_txt = "↻ Rodando…"
        tag_ep = "ativo"
        if status == "concluido":
            cor_live = VERDE
            prefixo_live = "✔"
            env = int(dados.get("enviados_cad") or 0)
            status_ep_txt = f"✔ {_fmt_int(env)}" if env else "✔ Em dia"
            tag_ep = "ok"
        elif status == "aviso":
            cor_live = AMBAR
            prefixo_live = "⚠"
            status_ep_txt = "⚠ Trava 30%"
            tag_ep = "alerta"
        elif status in ("erro", "parado"):
            cor_live = VERMELHO
            prefixo_live = "✖"
            erros_n = int(dados.get("com_erro") or 0)
            status_ep_txt = f"✖ {_fmt_int(erros_n)} erro(s)" if erros_n else "✖ Parado"
            tag_ep = "erro"
        elif status == "enviando":
            lote_num = dados.get("lote_num")
            lotes_est = dados.get("lotes_est")
            status_ep_txt = f"↻ Lote {lote_num}/{lotes_est}" if lote_num and lotes_est else "↻ Rodando…"

        self.lbl_live_status.config(text=f"{prefixo_live} {texto}", fg=cor_live)

        if endpoint and endpoint in ep.ENDPOINTS_POR_ID:
            self._status_live_endpoint[endpoint] = (http_txt, status_ep_txt, tag_ep)
            if endpoint in self.grade_ep.get_children():
                spec = ep.ENDPOINTS_POR_ID[endpoint]
                self.grade_ep.item(
                    endpoint,
                    values=(spec.metodo, spec.caminho_completo, http_txt, status_ep_txt),
                    tags=(tag_ep,),
                )
                self._atualizar_tags_selecao_treeview(self.grade_ep)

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
        self._atualizar_tags_selecao_treeview(self.grade_ep)

    def _ao_selecionar_endpoint(self) -> None:
        sel = self.grade_ep.selection()
        if not sel:
            return
        spec = ep.ENDPOINTS_POR_ID.get(sel[0])
        if not spec:
            return
        self._endpoint_atual = spec
        self._preencher_painel_json(spec)
        self._alternar_painel_dir(self._preferencia_painel_dir, explicito=False)

    def _preencher_painel_json(self, spec: ep.EspecificacaoEndpoint) -> None:
        badge_ro = " · Somente leitura" if spec.somente_leitura else ""
        if spec.publico and not spec.escopo:
            meta = f"Acesso público{badge_ro}"
        else:
            esc = spec.escopo or "autenticado"
            mod_txt = f" · Módulo: {spec.modulo}" if spec.modulo else ""
            meta = f"Escopo: {esc}{mod_txt}{badge_ro}"
        self.lbl_ep_meta.config(text=f"{spec.resumo} — {meta}")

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
        self._status_live_endpoint.pop(res.spec.id, None)
        if res.spec.id in self.grade_ep.get_children():
            http_txt, status_txt, tag = self._status_coluna_endpoint(res.spec)
            self.grade_ep.item(
                res.spec.id,
                values=(res.spec.metodo, res.spec.caminho_completo, http_txt, status_txt),
                tags=(tag,) if tag else (),
            )
            self._atualizar_tags_selecao_treeview(self.grade_ep)
        if self._endpoint_atual and self._endpoint_atual.id == res.spec.id:
            self._exibir_resultado_endpoint(res)

    def _limpar_resultados_endpoints(self) -> None:
        self._resultados_endpoints.clear()
        self._status_recurso.clear()
        self._status_live_endpoint.clear()
        self._sinal_status = None
        self._atividade_atual = None
        if hasattr(self, "pb_live"):
            self.pb_live["value"] = 0
        self._mostrar_erro_403(None)
        self._mostrar_saude_servidor(None)
        self._listar_endpoints()
        self._exibir_resultado_endpoint(None)
        self._listar_hist()

    # ------------------------------------------------------------------------------------------------------- Painel de Dados (dentro de Endpoints)
    def _listar_dados(self) -> None:
        tipo, chave = self._recurso_dados_atual()
        self.grade_dados.delete(*self.grade_dados.get_children())
        if tipo is None or chave is None:
            return
        busca = self.var_busca_dados.get().strip() if hasattr(self, "var_busca_dados") else ""
        centradas = {"ativo", "uf", "conta_como_real"}
        direita = set(k.COLUNAS_MOEDA) | {"saldo", "desconto_maximo_pct", "parcela", "total_parcelas", "caixa_master_quantidade", "oc_quantidade_escala4"}

        def _configurar_colunas(cols_tabela: list[str]) -> None:
            self.grade_dados["columns"] = cols_tabela
            for c in cols_tabela:
                anc = "center" if c in centradas else ("e" if c in direita else "w")
                larg = self._largura_coluna_dados(c)
                self.grade_dados.heading(c, text=k.rotulo_coluna(c), anchor=anc)
                self.grade_dados.column(c, width=larg, minwidth=max(64, larg - 24), anchor=anc, stretch=False)

        if tipo == "local":
            cols = k.colunas(chave)
            _configurar_colunas(cols)
            linhas = self.banco.linhas(chave, busca, 1000)
            for ln in linhas:
                self.grade_dados.insert("", "end", iid=ln["external_id"], values=[k.valor_exibido(c, ln.get(c)) for c in cols])
            total = self.banco.contar(chave)
            self.painel_dir.config(text=f"Dados — {k.ROTULOS[chave]} ({_fmt_int(total)})")
            txt_info = f"Exibindo {_fmt_int(len(linhas))} de {_fmt_int(total)}" if len(linhas) < total else ""
        else:
            cols = k.COLUNAS_RETORNO[chave]
            _configurar_colunas(cols)
            linhas = self.banco.listar_recebidos(chave, busca, 1000)
            for ln in linhas:
                self.grade_dados.insert("", "end", iid=str(ln["id"]), values=[k.valor_exibido(c, ln.get(c)) for c in cols])
            total = self.banco.contar_recebidos(chave)
            rec = k.TABELA_PARA_RECURSO_RETORNO[chave]
            rot = str(k.RECURSOS_RETORNO_ERP[rec]["rotulo_curto"])
            sufixo_ro = " · Somente leitura" if chave == "notas_fiscais_erp" else ""
            self.painel_dir.config(text=f"Recebidos do ERP — {rot} ({_fmt_int(total)}){sufixo_ro}")
            txt_info = f"Exibindo {_fmt_int(len(linhas))} de {_fmt_int(total)}" if len(linhas) < total else ""

        self._atualizar_tags_selecao_treeview(self.grade_dados)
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
            linhas_txt = [f"{k.rotulo_coluna(col)}: {k.valor_exibido(col, ln.get(col))}" for col in k.COLUNAS_RETORNO[chave]]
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
        geracao = self._geracao_perfil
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
            rot_campo = k.rotulo_coluna(c)
            eh_obrig = c in obrig
            if eh_obrig:
                self._rotulo_obrigatorio(
                    corpo, rot_campo, style_frame="TFrame", style_lbl="TLabel", bg=PEROLA
                ).grid(row=row_i, column=col_base, sticky="w", pady=2, padx=pad_lbl)
            else:
                ttk.Label(corpo, text=rot_campo).grid(row=row_i, column=col_base, sticky="w", pady=2, padx=pad_lbl)
            vs[c] = tk.StringVar(value=linha.get(c) or ("1" if c == "ativo" and novo else ""))
            ent = ttk.Entry(
                corpo, textvariable=vs[c], width=largura_entry,
                style="Obrigatorio.TEntry" if eh_obrig else "TEntry",
            )
            ent.grid(row=row_i, column=col_base + 1, sticky="w", pady=2)
            if c == "external_id" and not novo:
                ent.state(["disabled"])
        linha_base = linhas_por_col + 1
        ttk.Label(corpo, text=self._dica_formulario(cols_form), style="Apoio.TLabel").grid(
            row=linha_base, column=0, columnspan=colspan_total, sticky="w", pady=(8, 0)
        )
        var_enviar = tk.BooleanVar(value=False)
        ttk.Checkbutton(corpo, text="Enviar também ao ERP agora", variable=var_enviar).grid(
            row=linha_base + 1, column=0, columnspan=colspan_total, sticky="w", pady=(4, 0)
        )

        def gravar() -> None:
            if geracao != self._geracao_perfil:
                jan.destroy()
                return
            dados = {c: v.get().strip() for c, v in vs.items()}
            _, erros = k.para_registro(cad, dados)
            if erros and not messagebox.askyesno("Conferência", "O ERP vai recusar esta linha:\n\n" + "\n".join(erros) + "\n\nGravar mesmo assim?"):
                return
            self.banco.gravar(cad, dados)
            enviar_agora = bool(var_enviar.get())
            campos_alt = {c for c, val in dados.items() if (linha.get(c) or "") != val}
            jan.destroy()
            self._listar_dados()
            self._atualizar_resumo_base_local()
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

        caminho_banco = self.banco.caminho

        def rodar() -> None:
            try:
                with Banco(caminho_banco, inicializar=False) as banco_bg:
                    op = OperadorUnitario(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                    ok, resp, err, erros_fmt = op.criar(cad, dados)
                if cad == "estoque" and ok and resp:
                    self._publicar_evento(f"Estoque: saldo atualizado no ERP (HTTP {resp.status}).")
                elif erros_fmt:
                    self._publicar_evento(("log_erro", f"POST {k.ROTULOS[cad]}: formato inválido ({'; '.join(erros_fmt)})."))
                elif ok and resp:
                    self._publicar_evento(f"POST {k.ROTULOS[cad]}: {dados['external_id']} criado (HTTP {resp.status}).")
                elif err:
                    self._publicar_evento(("log_erro", f"POST {k.ROTULOS[cad]}: {err.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self._publicar_evento(("log_erro", str(e)))
        self._em_fundo(rodar)

    def _executar_unitario_patch(self, cad: str, external_id: str, dados: dict, campos_alterados: set[str]) -> None:
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return

        caminho_banco = self.banco.caminho

        def rodar() -> None:
            try:
                with Banco(caminho_banco, inicializar=False) as banco_bg:
                    op = OperadorUnitario(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                    ok, resp, err, erros_fmt = op.atualizar_parcial(cad, external_id, dados, campos_alterados)
                if erros_fmt:
                    self._publicar_evento(("log_erro", f"PATCH {k.ROTULOS[cad]}: formato inválido ({'; '.join(erros_fmt)})."))
                elif ok and resp:
                    self._publicar_evento(f"PATCH {k.ROTULOS[cad]}: {external_id} atualizado (HTTP {resp.status}).")
                elif err:
                    self._publicar_evento(("log_erro", f"PATCH {k.ROTULOS[cad]}: {err.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self._publicar_evento(("log_erro", str(e)))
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

            caminho_banco = self.banco.caminho

            def rodar_cancel() -> None:
                try:
                    with Banco(caminho_banco, inicializar=False) as banco_bg:
                        op = OperadorUnitario(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                        ok, resp, err = op.cancelar_pedido(str(ln["id"]), motivo.strip())
                    if ok:
                        self._publicar_evento(f"Pedido {ln['id']} cancelado (HTTP {resp.status}).")
                    elif err:
                        self._publicar_evento(("log_erro", f"Cancelar pedido: {err.mensagem}"))
                except (ErroRede, ErroModoApi) as e:
                    self._publicar_evento(("log_erro", str(e)))
            self._em_fundo(rodar_cancel)
            return

        if tipo == "retorno" and chave == "titulos_erp":
            ref_tit = ln.get("external_id") or ln["id"]
            if not messagebox.askyesno("Cancelar título", f"Cancelar logicamente o título {ref_tit} no ERP?"):
                return
            cli = self._cliente(exigir_rest=True)
            if not cli:
                return

            caminho_banco = self.banco.caminho

            def rodar_cancel_tit() -> None:
                try:
                    spec = ep.buscar_endpoint("DELETE", "/v1/titulos/{id}")
                    with Banco(caminho_banco, inicializar=False) as banco_bg:
                        sim = SimuladorEndpoints(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                        res = sim.executar(spec, params={"id": str(ln["id"])})
                    if res.ok:
                        self._publicar_evento(f"Título {ref_tit} cancelado no ERP (HTTP {res.resposta.status}).")
                    elif res.erro:
                        self._publicar_evento(("log_erro", f"Cancelar título: {res.erro.mensagem}"))
                except (ErroRede, ErroModoApi, ValueError) as e:
                    self._publicar_evento(("log_erro", str(e)))
            self._em_fundo(rodar_cancel_tit)
            return

        if tipo != "local" or not chave:
            return
        if messagebox.askyesno("Inativar", f"Inativar {ln['external_id']}? O ERP recebe a exclusão lógica (ativo = não)."):
            self.banco.inativar(chave, ln["external_id"])
            self._listar_dados()
            if self._ler_chave_ativa():
                cli = self._cliente(exigir_rest=True)
                if cli:
                    caminho_banco = self.banco.caminho

                    def rodar_del() -> None:
                        try:
                            with Banco(caminho_banco, inicializar=False) as banco_bg:
                                op = OperadorUnitario(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                                ok, resp, err = op.inativar(chave, ln["external_id"])
                            if chave == "estoque" and ok:
                                self._publicar_evento(f"Estoque: saldo atualizado no ERP (HTTP {resp.status}).")
                            elif ok:
                                self._publicar_evento(f"DELETE {k.ROTULOS[chave]}: {ln['external_id']} inativado no ERP (HTTP {resp.status}).")
                            elif err:
                                self._publicar_evento(("log_erro", f"{k.ROTULOS[chave]}: {err.mensagem}"))
                        except (ErroRede, ErroModoApi, ValueError) as e:
                            self._publicar_evento(("log_erro", str(e)))
                    self._em_fundo(rodar_del)

    def _excluir_dado(self) -> None:
        tipo, cad = self._recurso_dados_atual()
        if tipo != "local" or not cad:
            return
        ln = self._dado_selecionado()
        if ln and messagebox.askyesno("Excluir", f"Excluir {ln['external_id']} só do banco simulado?\nNo ERP ele continua; para tirar de lá, use Inativar."):
            self.banco.excluir(cad, ln["external_id"])
            self._listar_dados()
            self._atualizar_resumo_base_local()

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

    # ------------------------------------------------------------------------------------------------------- Operações HTTP (Enviar tudo / Receber tudo / Testar tudo / Executar)
    def _enfileirar_403(self, erro: ErroAmigavel) -> None:
        self._publicar_evento(("erro_403", erro))

    def _enfileirar_progresso(self, dados: dict) -> None:
        self._publicar_evento(("progresso", dados))

    def _cliente(self, exigir_rest: bool = False) -> ClienteApi | None:
        chave = self._ler_chave_ativa()
        if not chave or not self.empresa.empresa_conectada:
            messagebox.showwarning("Chave", "Informe a Chave da API na aba Empresa e clique em Salvar e conectar.")
            return None
        return ClienteApi(self.empresa.erp_url, self.empresa.conector_id, chave, modo_api=config.MODO_REST_V1)

    def _publicar_evento(self, evento: object) -> None:
        geracao = getattr(self._contexto_fundo, "geracao", self._geracao_perfil)
        self.fila.put((geracao, evento))

    def _em_fundo(self, alvo) -> None:
        geracao = self._geracao_perfil

        def executar() -> None:
            self._contexto_fundo.geracao = geracao
            alvo()

        threading.Thread(target=executar, daemon=True).start()

    def _enviar(self, confirmar: bool = True) -> None:
        if self.rodando:
            return
        cli = self._cliente()
        if not cli:
            return
        caminho_banco = self.banco.caminho
        geracao = self._geracao_perfil

        if confirmar:
            avisos_legada = self.banco.detectar_base_legada()
            if avisos_legada:
                if messagebox.askyesno(
                    "Base local desatualizada",
                    "A base local tem registros de versão antiga que o ERP pode rejeitar:\n"
                    + "\n".join(f"• {a}" for a in avisos_legada)
                    + "\n\nDeseja abrir 'Carregar pasta CSV…' agora para atualizar antes de enviar?",
                ):
                    self._carregar_pasta_csv()
                    return

        carga_completa = bool(self.var_carga_completa_bap.get())
        modo_envio = "completo" if carga_completa else "delta"

        if carga_completa and confirmar:
            ok = messagebox.askyesno(
                "Confirmar carga completa",
                "A carga completa vai:\n"
                "1. Enviar todos os 8 cadastros ativos do banco local;\n"
                "2. Inativar no Macuxi ERP os registros antigos fora desta carga.\n\n"
                "Se mais de 30% de algum cadastro for inativado, o ERP pausa o lote para confirmação no Log abaixo.\n\n"
                "Deseja continuar?",
            )
            if not ok:
                return

        if geracao != self._geracao_perfil:
            return
        self.rodando = True
        self._atualizar_estado_execucao()
        self.pb_live["value"] = 2
        self.lbl_live_status.config(
            text=f"↻ Iniciando envio ({'carga completa' if carga_completa else 'delta'})…", fg=AZUL_NOITE
        )

        banco_sinc = Banco(caminho_banco, inicializar=False)
        self.sinc = Sincronizador(
            banco_sinc, cli,
            aviso=self._publicar_evento,
            ao_erro_403=self._enfileirar_403,
            ao_progresso=self._enfileirar_progresso,
        )

        def rodar() -> None:
            try:
                rot_modo = "carga completa" if carga_completa else "delta"
                self._publicar_evento(f"Envio iniciado ({rot_modo} · {cli.prefixo}).")
                res = self.sinc.rodada(modo=modo_envio)
                self._publicar_evento(("fim_progresso", None))
                self._publicar_evento(
                    "Envio concluído."
                    + (f" Parados: {', '.join(k.ROTULOS[c] for c in res['parados'])}." if res["parados"] else "")
                )
            except ErroRede as e:
                self._publicar_evento(("log_erro", str(e)))
            finally:
                banco_sinc.close()
                self.rodando = False
                self._publicar_evento(("estado", None))
        self._em_fundo(rodar)

    def _receber(self) -> None:
        if self.rodando:
            return
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return
        self.rodando = True
        self._atualizar_estado_execucao()
        self.pb_live["value"] = 2
        self.lbl_live_status.config(text="↻ Iniciando recebimento do ERP…", fg=AZUL_NOITE)

        banco_receb = Banco(self.banco.caminho, inicializar=False)
        self.sinc_receb = SincronizadorRecebimento(
            banco_receb, cli,
            aviso=self._publicar_evento,
            ao_erro_403=self._enfileirar_403,
            ao_progresso=self._enfileirar_progresso,
        )

        def rodar() -> None:
            try:
                self._publicar_evento("Recebimento de pedidos, pré-cadastros, notas fiscais e títulos iniciado.")
                res = self.sinc_receb.rodada()
                self._publicar_evento(("recebidos", res))
                self._publicar_evento(("fim_progresso", None))
                if res["bloqueados"]:
                    self._publicar_evento(("log_erro", f"Recebimento com bloqueio/erro em: {', '.join(res['bloqueados'])}."))
                else:
                    self._publicar_evento("Recebimento concluído sem bloqueios.")
            except (ErroRede, ErroModoApi) as e:
                self._publicar_evento(("log_erro", str(e)))
            finally:
                banco_receb.close()
                self.rodando = False
                self._publicar_evento(("estado", None))
        self._em_fundo(rodar)

    def _testar_tudo(self) -> None:
        cli = self._cliente()
        if not cli:
            return
        self.rodando = True
        self._atualizar_estado_execucao()
        self.pb_live["value"] = 10
        self.lbl_live_status.config(text="↻ Testando saúde do servidor e permissões…", fg=AZUL_NOITE)

        def rodar() -> None:
            try:
                r_saude = cli.consultar_saude()
                info_saude = resumir_saude(r_saude)
                self._publicar_evento(("saude", info_saude))
                if info_saude["nivel"] == "erro":
                    self._publicar_evento(("log_erro", f"Saúde do servidor: {info_saude['resumo']}"))
                else:
                    self._publicar_evento(f"Saúde do servidor: {info_saude['resumo']}")
                res = cli.testar_permissoes()
                if not res["sinal_ok"]:
                    erro = res.get("erro_sinal")
                    msg = erro.mensagem if erro else explicar(res["sinal"])
                    self._publicar_evento(("sinal", (False, "Recusado")))
                    self._publicar_evento(("log_erro", f"Conexão recusada: {msg}"))
                    if erro and erro.status == 403:
                        self._publicar_evento(("erro_403", erro))
                    return
                self._publicar_evento(("sinal", (True, "Conectado")))
                self._publicar_evento(("permissoes", res))
                total = len(res["permissoes"])
                lib = sum(1 for p in res["permissoes"] if p["liberado"])
                self._publicar_evento(("fim_progresso", None))
                self._publicar_evento(f"Teste concluído: {lib}/{total} recursos liberados.")
            except ErroRede as e:
                self._publicar_evento(("saude", {"nivel": "erro", "resumo": str(e)}))
                self._publicar_evento(("sinal", (False, "Sem rede")))
                self._publicar_evento(("log_erro", str(e)))
            finally:
                self.rodando = False
                self._publicar_evento(("estado", None))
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
            chave = self._ler_chave_ativa() or ""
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

        self.lbl_live_status.config(text=f"↻ Executando {spec.metodo} {spec.caminho_completo}…", fg=AZUL_NOITE)

        caminho_banco = self.banco.caminho

        def rodar() -> None:
            try:
                with Banco(caminho_banco, inicializar=False) as banco_bg:
                    sim = SimuladorEndpoints(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                    res = sim.executar(spec, params=params, query=query, corpo=corpo)
                self._publicar_evento(("endpoint_res", res))
                if res.ok:
                    self._publicar_evento(f"Endpoint {res.spec.metodo} {res.caminho_resolvido} → HTTP {res.resposta.status} ({res.latencia_ms} ms).")
                elif res.erro:
                    self._publicar_evento(("log_erro", f"Endpoint {res.spec.id}: {res.erro.mensagem}"))
            except (ErroRede, ErroModoApi, ValueError) as e:
                self._publicar_evento(("log_erro", str(e)))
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
        self._log("Parada pedida: a operação em andamento termina no ERP; nada novo é enviado.")

    # ------------------------------------------------------------------------------------------------------- Log unificado (dentro de Endpoints)
    def _atualizar_log_e_pendencias(self) -> None:
        self._listar_hist(mostrar_aviso_data=True)
        chave = self._ler_chave_ativa()
        if not chave:
            self.lbl_pendencias.config(text="Pendências: sem chave", fg=TEXTO_APOIO)
            return
        cli = ClienteApi(self.empresa.erp_url, self.empresa.conector_id, chave, modo_api=config.MODO_REST_V1)
        self.lbl_pendencias.config(text="Pendências: consultando…", fg=TEXTO_SEC)

        caminho_banco = self.banco.caminho

        def rodar() -> None:
            try:
                pendentes_nao_zero = []
                total_pend = 0
                with Banco(caminho_banco, inicializar=False) as banco_bg:
                    for c in k.ORDEM:
                        r = cli.cursor(c)
                        if r.status != 200:
                            self._publicar_evento(("pendencias_txt", (f"Pendências: HTTP {r.status} em {k.ROTULOS[c]}", VERMELHO)))
                            return
                        qtd = banco_bg.pendentes(c, (r.json or {}).get("cursor"))
                        total_pend += qtd
                        if qtd > 0:
                            pendentes_nao_zero.append(f"{k.ROTULOS[c]}: {qtd}")
                if total_pend == 0:
                    self._publicar_evento(("pendencias_txt", ("Pendências: 0", VERDE)))
                else:
                    resumo = " · ".join(pendentes_nao_zero[:3]) + ("…" if len(pendentes_nao_zero) > 3 else "")
                    self._publicar_evento(("pendencias_txt", (f"Pendências ({total_pend}): {resumo}", AMBAR)))
            except ErroRede:
                self._publicar_evento(("pendencias_txt", ("Pendências: ERP inacessível", VERMELHO)))
        self._em_fundo(rodar)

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
        busca = self.var_ep_busca.get().strip() if hasattr(self, "var_ep_busca") else ""
        rec_sel = self._recurso_combo_ep()
        itens = self.banco.historico(
            limite=1000, operacao="todas", filtro=busca, data_de=de_dt, data_ate=ate_dt,
        )
        if rec_sel != "todos":
            cad_local = REC_PARA_CAD.get(rec_sel, "")
            itens = [
                h for h in itens
                if rec_sel in str(h.get("recurso_rest") or "")
                or str(h.get("cadastro") or "") in (rec_sel, cad_local)
            ]
        self._historico_atual = itens
        self.hist.delete(*self.hist.get_children())
        n_ok = n_alerta = n_erro = 0
        for i, h in enumerate(self._historico_atual):
            op_cod = h.get("operacao") or "lote"
            op_rot = ROTULO_OPERACAO.get(op_cod, op_cod)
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
            dt_txt = k.data_hora_local(h.get("em") or "")
            if len(dt_txt) >= 19 and dt_txt[2] == "/" and dt_txt[5] == "/":
                dt_txt = dt_txt[:5] + dt_txt[10:]
            valores = [
                dt_txt,
                op_rot,
                h.get("recurso_rest") or "",
                "" if http_st is None else str(http_st),
                status,
                "" if h.get("recebidas") is None else str(h.get("recebidas")),
                "" if h.get("com_erro") is None else str(h.get("com_erro")),
            ]
            self.hist.insert("", "end", iid=str(i), values=valores, tags=(tag,) if tag else ())
        total = len(self._historico_atual)
        if not self.rodando and self._atividade_atual is None:
            resumo_txt = f"{total} registro(s)  ·  {n_ok} OK  ·  {n_alerta} alerta(s)  ·  {n_erro} erro(s)"
            cor_res = VERMELHO if n_erro else (AMBAR if n_alerta else AZUL_NOITE)
            self.lbl_live_status.config(text=resumo_txt, fg=cor_res)
        self._atualizar_tags_selecao_treeview(self.hist)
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
        chave_salva = self._ler_chave_ativa() or ""
        if chave_salva:
            segredos.append(chave_salva)
        conteudo = formatar_historico_txt(
            self._historico_atual,
            versao_simulador=VERSAO_SIMULADOR,
            filtro_operacao=self.var_ep_recurso.get() if hasattr(self, "var_ep_recurso") else "Todos",
            filtro_data_de=self.var_data_de.get().strip() if hasattr(self, "var_data_de") else "",
            filtro_data_ate=self.var_data_ate.get().strip() if hasattr(self, "var_data_ate") else "",
            filtro_busca=self.var_ep_busca.get().strip() if hasattr(self, "var_ep_busca") else "",
            obter_erros_linha=self.banco.erros,
            rotulos_operacao=ROTULO_OPERACAO,
            rotulos_cadastro={**k.ROTULOS_RECURSOS_REST, **k.ROTULOS_TABELAS_RETORNO, **k.ROTULOS},
            chaves_sensiveis=segredos,
        )
        Path(arq).write_text(conteudo, encoding="utf-8")
        self._log(f"Log exportado ({len(self._historico_atual)} registro(s)) para {Path(arq).name}.")
        messagebox.showinfo("Exportar TXT", f"{len(self._historico_atual)} registro(s) exportado(s) para:\n{arq}")

    def _item_hist_selecionado(self) -> dict | None:
        sel = self.hist.selection()
        if not sel:
            return None
        try:
            idx = int(sel[0])
        except ValueError:
            return None
        return self._historico_atual[idx] if 0 <= idx < len(self._historico_atual) else None

    def _atualizar_detalhe_hist(self) -> None:
        item = self._item_hist_selecionado()
        if not item:
            if self.faixa_erro_log.winfo_manager() == "grid":
                self.faixa_erro_log.grid_remove()
            if self.bt_confirmar_inativacao.winfo_manager() == "pack":
                self.bt_confirmar_inativacao.pack_forget()
            return

        status = str(item.get("status") or "")
        if status == "aguardando_confirmacao":
            if self.bt_confirmar_inativacao.winfo_manager() != "pack":
                self.bt_confirmar_inativacao.pack(side="left", padx=(6, 0), after=self.bt_limpar_filtros)
        elif self.bt_confirmar_inativacao.winfo_manager() == "pack":
            self.bt_confirmar_inativacao.pack_forget()

        lote_id = str(item.get("lote_id") or "")
        erros = self.banco.erros(lote_id) if lote_id else []
        detalhe = str(item.get("detalhe") or "").strip()
        http_st = item.get("http_status")
        tem_erro = bool(erros) or bool(item.get("com_erro")) or (http_st is not None and int(http_st) >= 400)
        if tem_erro:
            if erros:
                e0 = erros[0]
                resumo = (
                    f"✖ {len(erros)} erro(s) por linha — ex.: {e0.get('external_id') or '-'} · "
                    f"{e0.get('campo') or '-'}: {e0.get('mensagem') or e0.get('codigo') or '-'} "
                    f"(duplo clique para ver todos)"
                )
            else:
                resumo = f"✖ {detalhe[:160] or status} (duplo clique para detalhes)"
            self.lbl_erro_log.config(text=resumo)
            self.faixa_erro_log.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        elif self.faixa_erro_log.winfo_manager() == "grid":
            self.faixa_erro_log.grid_remove()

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

        caminho_banco = self.banco.caminho

        def rodar() -> None:
            try:
                with Banco(caminho_banco, inicializar=False) as banco_bg:
                    sinc = Sincronizador(banco_bg, cli, aviso=self._publicar_evento, ao_erro_403=self._enfileirar_403)
                    sinc.confirmar_inativacao_lote(lote_id, cadastro, token.strip())
            except (ErroRede, ErroModoApi) as e:
                self._publicar_evento(("log_erro", str(e)))
        self._em_fundo(rodar)

    # ------------------------------------------------------------------------------------------------------- Log da sessão e fila
    def _log(self, msg: str, erro: bool = False) -> None:
        linha = f"{datetime.now():%d/%m %H:%M:%S}  {msg}"
        self._eventos_sessao.append(linha)
        if len(self._eventos_sessao) > 200:
            self._eventos_sessao = self._eventos_sessao[-200:]
        if hasattr(self, "lbl_live_status"):
            if erro:
                self.lbl_live_status.config(text=f"✖ {msg[:120]}", fg=VERMELHO)
            elif not self.rodando:
                self.lbl_live_status.config(text=msg[:120], fg=AZUL_NOITE)

    def _ler_fila(self) -> None:
        mudou_hist = False
        mudou_dados = False
        while not self.fila.empty():
            evento = self.fila.get()
            if isinstance(evento, tuple) and len(evento) == 2 and isinstance(evento[0], int):
                geracao, evento = evento
                if geracao != self._geracao_perfil and evento != ("estado", None):
                    continue
            if isinstance(evento, tuple) and len(evento) == 2:
                tipo, dado = evento
                if tipo == "estado":
                    self._atualizar_estado_execucao()
                elif tipo == "progresso" and isinstance(dado, dict):
                    self._aplicar_progresso_live(dado)
                    mudou_hist = True
                elif tipo == "fim_progresso":
                    self.pb_live["value"] = 100
                    self._atividade_atual = None
                    mudou_hist = True
                elif tipo == "empresa_erp" and isinstance(dado, dict):
                    self._aplicar_empresa_erp(dado)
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
        self.after(250, self._ler_fila)


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
