"""Tela do Macuxi ERP · Simulador do banco do cliente (Tkinter, sem dependência além do Python).

2 abas:
- Empresa: conexão só com Chave da API (sem login de admin), lista de empresas com edição em janela,
  dados da empresa puxados automaticamente do ERP (somente leitura), links do ambiente, resumo da base local
  com alerta de base legada e botão Carregar pasta CSV… (com Popup de Conferência dos 8 CSVs).
- Endpoints: barra única de filtros no topo (Recurso, Método, De, Até, Buscar), catálogo REST v1 à esquerda
  com status em tempo real, painel contextual Dados/JSON no topo direito, Log e atividade em tempo real
  (com barra de progresso e erros por linha) no quadrante inferior direito e rodapé único com
  Enviar tudo, Receber tudo, Testar tudo, Ações ▾, Executar este endpoint (contextual), Exportar TXT, Limpar filtros e Parar.
"""
from __future__ import annotations

import csv
import json
import os
import queue
import sqlite3
import threading
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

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
from .banco import Banco, formatar_historico_txt, parsear_data_filtro, registro_tem_erro, validar_pasta_csv
from .marca import MACUXI_ERP_LOGO_NEGATIVO_PNG_B64, MACUXI_SIMBOLO_NEGATIVO_PNG_B64


def _fmt_int(valor: int) -> str:
    return f"{int(valor):,}".replace(",", ".")


def _destino_empresa(url: str) -> str:
    """Omitir credenciais, caminho, consulta e fragmento ao distinguir homônimos."""
    try:
        destino = urlsplit(url if "://" in url else f"https://{url}")
        host = destino.hostname or "ERP"
        if ":" in host:
            host = f"[{host}]"
        return f"{host}:{destino.port}" if destino.port is not None else host
    except ValueError:
        return "ERP"


def _intervalo_envio(valor: object) -> int | None:
    """O temporizador do Tcl recebe um inteiro assinado de 64 bits em milissegundos."""
    texto = str(valor).strip()
    if not texto.isdecimal():
        return None
    try:
        minutos = int(texto)
    except ValueError:
        return None
    return minutos if 1 <= minutos <= (2**63 - 1) // 60_000 else None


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


class ReferenciasProduto(ttk.Frame):
    """Mostra somente os pares adicionais preenchidos ou pedidos pelo usuário."""

    def __init__(self, parent, original: str):
        super().__init__(parent, style="Card.TFrame")
        self._original = original
        self._limite = k.MAX_REFERENCIAS - k.NUM_REFERENCIAS_FIXAS
        self.linhas: list[tuple[ttk.Label, ttk.Entry, ttk.Entry, ttk.Button]] = []
        for coluna in (1, 2):
            self.columnconfigure(coluna, weight=1, uniform="referencias")
        self.titulo = ttk.Label(self, style="Card.TLabel")
        self.titulo.grid(row=0, column=0, columnspan=3, sticky="w")
        self.bt_adicionar = ttk.Button(self, text="Adicionar referência", command=self.adicionar)
        self.bt_adicionar.grid(row=0, column=3, sticky="e")
        self._cabecalhos = [ttk.Label(self, text=t, style="CardApoio.TLabel") for t in ("Nº", "Código", "Marca")]
        try:
            self._iniciais = k.ler_referencias_adicionais(original, para_edicao=True)
        except ValueError:
            self._iniciais = None
            self.titulo.config(text="Referências adicionais inválidas. A lista original será preservada.")
            self.bt_adicionar.config(text="Substituir lista", command=self._substituir)
            return
        for item in self._iniciais:
            self.adicionar(item["codigo"], item["marca_nome"], focar=False)
        self._atualizar()

    def _substituir(self) -> None:
        if messagebox.askyesno(
            "Substituir referências adicionais?",
            "Começar uma nova lista? Ao gravar o produto, a lista anterior será removida.",
            parent=self.winfo_toplevel(), default="no",
        ):
            self._iniciais = []
            self._original = ""
            self.bt_adicionar.config(text="Adicionar referência", command=self.adicionar)
            self.adicionar()

    def adicionar(self, codigo: str = "", marca: str = "", *, focar: bool = True) -> None:
        if self._iniciais is None or len(self.linhas) >= self._limite:
            return
        numero = ttk.Label(self, style="CardApoio.TLabel")
        cod = ttk.Entry(self)
        cod.insert(0, codigo)
        nome = ttk.Entry(self)
        nome.insert(0, marca)
        remover = ttk.Button(self, text="Excluir", style="Danger.TButton", command=lambda: self._remover(linha))
        linha = (numero, cod, nome, remover)
        self.linhas.append(linha)
        if focar:
            self._atualizar()
            self.update_idletasks()
            cod.focus_set()

    def _atualizar(self) -> None:
        self.titulo.config(text=f"Referências adicionais · {len(self.linhas)} de {self._limite}")
        self.bt_adicionar.state(["disabled"] if len(self.linhas) >= self._limite else ["!disabled"])
        self.bt_adicionar.grid_configure(row=len(self.linhas) + 2 if self.linhas else 0, pady=(6, 0))
        self.bt_adicionar.lift()
        for i, cabecalho in enumerate(self._cabecalhos):
            if self.linhas:
                cabecalho.grid(row=1, column=i, sticky="w", pady=(6, 0))
            else:
                cabecalho.grid_remove()
        for i, (numero, codigo, marca, remover) in enumerate(self.linhas, start=1):
            numero.config(text=str(k.NUM_REFERENCIAS_FIXAS + i))
            numero.grid(row=i + 1, column=0, sticky="w", padx=(0, 12))
            codigo.grid(row=i + 1, column=1, sticky="ew", padx=(0, 12), pady=3)
            marca.grid(row=i + 1, column=2, sticky="ew", padx=(0, 12), pady=3)
            remover.grid(row=i + 1, column=3, sticky="e", pady=3)

    def _remover(self, linha) -> None:
        indice = self.linhas.index(linha)
        self.linhas.remove(linha)
        for widget in linha:
            widget.destroy()
        self._atualizar()
        if self.linhas:
            self.linhas[min(indice, len(self.linhas) - 1)][1].focus_set()
        else:
            self.bt_adicionar.focus_set()

    def validar(self) -> bool:
        for numero, codigo, marca, _ in self.linhas:
            cod, nome = codigo.get().strip(), marca.get().strip()
            if (cod or nome) and (erro := k.erro_referencia(cod, nome)):
                campo, orientacao = erro
                ficha = self.winfo_toplevel()
                messagebox.showwarning(
                    "Referências adicionais", f"Referência {numero.cget('text')}, {orientacao}.", parent=ficha,
                )
                ficha.focar(codigo if campo == "codigo" else marca)
                return False
        return True

    def get(self) -> str:
        itens = [
            {"marca_nome": marca.get().strip(), "codigo": codigo.get().strip()}
            for _, codigo, marca, _ in self.linhas
        ]
        if self._iniciais is None or itens == self._iniciais:
            return self._original
        itens = [item for item in itens if item["marca_nome"] or item["codigo"]]
        if itens == self._iniciais:
            return self._original
        return json.dumps(itens, ensure_ascii=False, separators=(",", ":")) if itens else ""


class JanelaCadastro(tk.Toplevel):
    """Ficha modal com área rolável e comandos sempre à vista."""

    def __init__(self, app, titulo: str, origem: ttk.Treeview, largura: int):
        super().__init__(app)
        self.withdraw()
        self.title(titulo)
        self.transient(app)
        self.configure(bg=BRANCO, highlightthickness=1, highlightbackground=AZUL_NOITE)
        self.origem = origem
        self._geracao_perfil = app._geracao_perfil
        self.largura = min(largura, self.winfo_screenwidth() - 48)
        self.entradas: dict[str, ttk.Entry] = {}
        self.rotulos: dict[str, ttk.Widget] = {}
        self.variaveis: dict[str, tk.Variable] = {}
        self.referencias: ReferenciasProduto | None = None
        self._inicial: dict = {}

        tk.Label(self, text=titulo, anchor="w", bg=AZUL_NOITE, fg=BRANCO,
                 font=("Segoe UI", 12, "bold"), padx=18, pady=12).pack(fill="x")

        self.rodape = ttk.Frame(self, padding=(18, 12))
        self.rodape.pack(side="bottom", fill="x")
        ttk.Separator(self).pack(side="bottom", fill="x")
        self.tela = tk.Canvas(self, width=1, height=1, background=BRANCO, highlightthickness=0)
        self.barra = ttk.Scrollbar(self, orient="vertical", command=self.tela.yview)
        self.tela.configure(yscrollcommand=self.barra.set)
        self.barra.pack(side="right", fill="y")
        self.tela.pack(fill="both", expand=True)
        self.corpo = ttk.Frame(self.tela, padding=(12, 10), style="Card.TFrame")
        interior = self.tela.create_window(0, 0, anchor="nw", window=self.corpo)
        self.tela.bind("<Configure>", lambda e: self.tela.itemconfigure(interior, width=e.width))
        self.corpo.bind("<Configure>", lambda e: self.tela.configure(scrollregion=self.tela.bbox("all")))
        self.bind("<MouseWheel>", lambda e: self.tela.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.bind("<Button-4>", lambda e: self.tela.yview_scroll(-1, "units"))
        self.bind("<Button-5>", lambda e: self.tela.yview_scroll(1, "units"))
        self.bind("<FocusIn>", lambda e: self._mostrar_campo(e.widget))
        self.protocol("WM_DELETE_WINDOW", self.cancelar)
        self.bind("<Escape>", lambda _e: self.cancelar())

    def campo(
        self, nome: str, texto: str, valor: str, linha: int, coluna: int = 0,
        *, obrigatorio: bool = False, **opcoes,
    ) -> ttk.Entry:
        self.corpo.columnconfigure(coluna, weight=1, uniform="campos")
        if obrigatorio:
            rotulo = ttk.Frame(self.corpo, style="Card.TFrame")
            ttk.Label(rotulo, text=texto, style="Card.TLabel").pack(side="left")
            tk.Label(rotulo, text="*", bg=BRANCO, fg=VERMELHO, font=("Segoe UI", 10, "bold"),
                     bd=0, padx=1).pack(side="left")
            opcoes.setdefault("style", "Obrigatorio.TEntry")
        else:
            rotulo = ttk.Label(self.corpo, text=texto, style="Card.TLabel")
        rotulo.grid(row=2 * linha, column=coluna, sticky="w", padx=6, pady=(5, 2))
        self.rotulos[nome] = rotulo
        self.variaveis[nome] = tk.StringVar(self, value=valor)
        entrada = ttk.Entry(self.corpo, textvariable=self.variaveis[nome], width=1, **opcoes)
        entrada.grid(row=2 * linha + 1, column=coluna, sticky="ew", padx=6, pady=(0, 6))
        self.entradas[nome] = entrada
        return entrada

    def focar(self, campo: ttk.Entry) -> None:
        campo.focus_set()
        self._mostrar_campo(campo)

    def _mostrar_campo(self, campo) -> None:
        if not str(campo).startswith(f"{self.corpo}."):
            return
        altura = self.corpo.winfo_height()
        inicio, fim = self.tela.yview()
        posicao = campo.winfo_rooty() - self.corpo.winfo_rooty()
        acima = posicao - 30
        abaixo = posicao + campo.winfo_height() + 6
        if self.referencias and self.referencias.linhas and campo in self.referencias.linhas[-1]:
            abaixo += self.referencias.bt_adicionar.winfo_height() + 10
        if acima < inicio * altura:
            self.tela.yview_moveto(max(0, acima) / altura)
        elif abaixo > fim * altura:
            self.tela.yview_moveto((abaixo - self.tela.winfo_height()) / altura)

    def valores(self) -> dict:
        dados = {nome: var.get() for nome, var in self.variaveis.items()}
        if self.referencias is not None:
            dados["referencias_adicionais"] = self.referencias.get()
        return dados

    def perfil_ativo(self) -> bool:
        return self.master._mesmo_perfil(self._geracao_perfil, parent=self)

    def abrir(self, texto: str, gravar, foco: str) -> None:
        self._inicial = self.valores()
        self.bt_gravar = ttk.Button(self.rodape, text=texto, style="Primary.TButton", command=gravar)
        self.bt_gravar.pack(side="left")
        self.bt_cancelar = ttk.Button(self.rodape, text="Cancelar", command=self.cancelar)
        self.bt_cancelar.pack(side="left", padx=8)
        self.update_idletasks()
        self.largura = min(self.winfo_screenwidth() - 48, max(self.largura, self.winfo_reqwidth()))
        altura_fixa = self.winfo_reqheight() - self.barra.winfo_reqheight()
        altura = min(self.winfo_screenheight() - 100, altura_fixa + self.corpo.winfo_reqheight())
        self.minsize(self.largura, min(altura, 260))
        x = self.master.winfo_rootx() + (self.master.winfo_width() - self.largura) // 2
        y = self.master.winfo_rooty() + (self.master.winfo_height() - altura) // 2
        x = max(0, min(x, self.winfo_screenwidth() - self.largura - 16))
        y = max(32, min(y, self.winfo_screenheight() - altura - 60))
        self.geometry(f"{self.largura}x{altura}+{x}+{y}")
        self.deiconify()
        self.update_idletasks()
        self.grab_set()
        self.entradas[foco].focus_force()

    def cancelar(self) -> None:
        if self.valores() != self._inicial and not messagebox.askyesno(
            "Descartar alterações?", "Descartar as alterações desta ficha?", parent=self, default="no",
        ):
            return
        self.fechar()

    def fechar(self) -> None:
        self.destroy()
        self.origem.focus_set()


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"Macuxi ERP · Simulador v{VERSAO_SIMULADOR}")
        self.geometry("1280x760")
        self.minsize(1020, 620)
        self.configure(bg=PEROLA)
        self.protocol("WM_DELETE_WINDOW", self._fechar_app)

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
        self._geracao_historico: int | None = None
        self._eventos_sessao: list[str] = []
        self._mapa_empresas_salvas: dict[str, dict] = {}
        self._endpoints_filtrados: list[ep.EspecificacaoEndpoint] = []
        self._resultados_endpoints: dict[str, ResultadoSimulacaoEndpoint] = {}
        self._consultas_pagamento: dict[str, dict] = {}
        self._exemplo_pagamento: tuple[dict, str, dict | None, str, ep.PlanoPagamento] | None = None
        self._status_recurso: dict[str, tuple[bool, str]] = {}
        self._status_live_endpoint: dict[str, tuple[str, str, str]] = {}
        self._sinal_status: tuple[bool, str] | None = None
        self._endpoint_atual: ep.EspecificacaoEndpoint | None = None
        self._geracao_endpoint: int | None = None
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
        self.after(500, self._importar_inicial, self._geracao_perfil)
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
        if not chave and (legado := self._perfil_legado_unico()):
            chave = config.ler_chave(legado)
        return chave

    def _perfil_legado_unico(self) -> str | None:
        """O identificador antigo não distinguia porta e caminho de um mesmo host."""
        if not self.empresa.empresa_conectada or not self.empresa.cnpj:
            return None
        legado = self._perfil_ativo_id()
        ativo = config.chave_banco_perfil(self.empresa)
        for item in self.empresa.empresas_salvas:
            if not isinstance(item, dict) or config.chave_perfil_salvo(item) == ativo:
                continue
            outro = config.chave_perfil_empresa(item.get("erp_url"), item.get("conector_id"), item.get("cnpj"))
            if outro == legado:
                return None
        return legado

    def _abrir_banco_perfil(self, rascunho: Path | None = None) -> Banco:
        return Banco.abrir_perfil(
            config.pasta_dados(), config.chave_banco_perfil(self.empresa),
            config.destino_legado_atribuivel(self.empresa), rascunho=rascunho,
        )

    def _trocar_banco_perfil(self, rascunho: Path | None = None) -> None:
        self._geracao_perfil += 1
        # A troca invalida até os painéis ocultos, independentemente dos filtros.
        self._limpar_endpoint_selecionado()
        self.var_busca_dados.set("")
        self._limpar_historico()
        self.var_carga_completa_bap.set(False)
        self._ao_alternar_carga_completa()
        if Path(self.banco.caminho).parent.name != config.chave_banco_perfil(self.empresa):
            anterior = self.banco
            self.banco = self._abrir_banco_perfil(rascunho)
            anterior.close()
        self._eventos_sessao.clear()
        self.lbl_live_status.config(text="Perfil alterado.")
        self.lbl_pendencias.config(text="Pendências: —", fg=TEXTO_APOIO)
        self._limpar_resultados_endpoints()
        self._atualizar_resumo_base_local()

    def _mesmo_perfil(self, geracao: int, *, parent=None) -> bool:
        """O Tk pode processar uma troca de empresa mesmo durante um diálogo modal."""
        if geracao == self._geracao_perfil:
            return True
        messagebox.showwarning("Empresa alterada", "Repita a operação na empresa de origem.", parent=parent or self)
        return False

    def _confirmar_no_perfil(self, titulo: str, texto: str) -> bool:
        geracao = self._geracao_perfil
        return messagebox.askyesno(titulo, texto, parent=self, default="no") and self._mesmo_perfil(geracao)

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
        self.bt_nova_empresa = ttk.Button(
            self.rodape_empresa, text="Nova empresa", style="Primary.TButton",
            command=lambda: self._formulario_empresa(nova=True),
        )
        self.bt_nova_empresa.pack(side="left")
        self.bt_editar_conexao = ttk.Button(
            self.rodape_empresa, text="Editar conexão", command=lambda: self._formulario_empresa(nova=False),
        )
        self.bt_editar_conexao.pack(side="left", padx=(6, 0))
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

        esq = ttk.LabelFrame(self.colunas_emp, text="Empresas", padding=(12, 6))
        esq.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        esq.columnconfigure(0, weight=1)

        dir_ = ttk.LabelFrame(self.colunas_emp, text="Empresa conectada", padding=(12, 6))
        dir_.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        dir_.columnconfigure(1, weight=1)

        self.vars = {
            nome: tk.StringVar(value=str(getattr(self.empresa, nome)))
            for nome in ("erp_url", "conector_id", "intervalo_min", "pasta_mockup")
        }
        self.var_envio_auto = tk.BooleanVar(value=self.empresa.envio_automatico)
        self.var_chave = tk.StringVar()
        self.grade_empresas = ttk.Treeview(
            esq, show="headings", columns=("nome", "cnpj", "conector"), selectmode="browse", height=4,
        )
        for chave, nome, largura in (("nome", "Empresa", 184), ("cnpj", "CNPJ", 148), ("conector", "Conector", 102)):
            self.grade_empresas.heading(chave, text=nome, anchor="w")
            self.grade_empresas.column(chave, minwidth=75, width=largura)
        self.grade_empresas.grid(row=0, column=0, sticky="nsew")
        barra = ttk.Scrollbar(esq, orient="vertical", command=self.grade_empresas.yview)
        barra.grid(row=0, column=1, sticky="ns")
        self.grade_empresas.configure(yscrollcommand=barra.set)
        self._configurar_tags_contraste_treeview(self.grade_empresas)
        self.grade_empresas.bind("<<TreeviewSelect>>", lambda _e: self._ao_selecionar_empresa_salva(), add="+")
        self.grade_empresas.bind("<Double-1>", lambda _e: self._formulario_empresa(nova=False))
        self.grade_empresas.bind("<Return>", lambda _e: self._formulario_empresa(nova=False))
        esq.rowconfigure(0, weight=1)
        self.lbl_chave = ttk.Label(esq, text="", style="CardApoio.TLabel")
        self.lbl_chave.grid(row=1, column=0, columnspan=2, sticky="w", pady=(8, 0))

        # --- Card direito: Empresa conectada (puxada automaticamente do ERP, somente leitura) ---
        ttk.Label(dir_, text="Razão social", style="Card.TLabel").grid(row=0, column=0, sticky="w", pady=2, padx=(0, 10))
        self.lbl_emp_razao = self._campo_ro(dir_, fonte=("Segoe UI", 10, "bold"))
        self.lbl_emp_razao.grid(row=0, column=1, sticky="ew", pady=2)

        ttk.Label(dir_, text="Nome fantasia", style="Card.TLabel").grid(row=1, column=0, sticky="w", pady=2, padx=(0, 10))
        self.lbl_emp_fantasia = self._campo_ro(dir_)
        self.lbl_emp_fantasia.grid(row=1, column=1, sticky="ew", pady=2)

        ttk.Label(dir_, text="CNPJ", style="Card.TLabel").grid(row=2, column=0, sticky="w", pady=2, padx=(0, 10))
        linha_cnpj = ttk.Frame(dir_, style="Card.TFrame")
        linha_cnpj.grid(row=2, column=1, sticky="ew", pady=2)
        linha_cnpj.columnconfigure(0, weight=1)
        self.lbl_emp_cnpj = self._campo_ro(linha_cnpj)
        self.lbl_emp_cnpj.grid(row=0, column=0, sticky="ew")
        ttk.Label(linha_cnpj, text="UF", style="Card.TLabel").grid(row=0, column=1, sticky="w", padx=(12, 6))
        self.lbl_emp_uf = self._campo_ro(linha_cnpj, width=4)
        self.lbl_emp_uf.grid(row=0, column=2, sticky="e")

        ttk.Label(dir_, text="Cidade", style="Card.TLabel").grid(row=3, column=0, sticky="w", pady=2, padx=(0, 10))
        linha_cid = ttk.Frame(dir_, style="Card.TFrame")
        linha_cid.grid(row=3, column=1, sticky="ew", pady=2)
        linha_cid.columnconfigure(0, weight=1)
        self.lbl_emp_cidade = self._campo_ro(linha_cid)
        self.lbl_emp_cidade.grid(row=0, column=0, sticky="ew")
        ttk.Label(linha_cid, text="Filiais no ERP", style="Card.TLabel").grid(row=0, column=1, sticky="w", padx=(12, 6))
        self.lbl_emp_filiais = self._campo_ro(linha_cid, width=5)
        self.lbl_emp_filiais.grid(row=0, column=2, sticky="e")

        ttk.Label(dir_, text="Domínio", style="Card.TLabel").grid(row=4, column=0, sticky="w", pady=2, padx=(0, 10))
        self.lbl_dominio_emp = self._campo_ro(dir_, fonte=("Consolas", 9, "bold"), fg=AZUL_NOITE)
        self.lbl_dominio_emp.grid(row=4, column=1, sticky="ew", pady=2)

        self.lbl_emp_origem = ttk.Label(dir_, text="", style="CardApoio.TLabel")
        self.lbl_emp_origem.grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self._atualizar_rotulo_chave()
        self._listar_empresas()
        self._atualizar_campos_empresa_erp()

        # Bloco full-width 1: Links do ambiente em linha única
        links_box = ttk.LabelFrame(f, text="Links do ambiente", padding=(12, 4))
        links_box.pack(fill="x", pady=(6, 0))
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
        resumo_box = ttk.LabelFrame(f, text="Base local e sincronização", padding=(12, 6))
        resumo_box.pack(fill="both", expand=True, pady=(6, 0))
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
            bloco.grid(row=r_c, column=c_c, sticky="w", padx=(0, 16), pady=1)
            ttk.Label(bloco, text=f"{k.ROTULOS[cad]}:", style="CardApoio.TLabel").pack(side="left", padx=(0, 6))
            lbl_v = ttk.Label(bloco, text="0", background=BRANCO, foreground=GRAFITE, font=("Segoe UI", 10, "bold"))
            lbl_v.pack(side="left")
            self._lbl_cont_cad[cad] = lbl_v

        ttk.Separator(resumo_box, orient="horizontal").grid(row=1, column=0, columnspan=2, sticky="ew", pady=4)
        self.lbl_resumo_sinc = ttk.Label(resumo_box, text="", style="Card.TLabel")
        self.lbl_resumo_sinc.grid(row=2, column=0, columnspan=2, sticky="w")
        self._atualizar_resumo_base_local()

    def _listar_empresas(self) -> None:
        grade = self.grade_empresas
        posicao = grade.yview()[0]
        grade.delete(*grade.get_children())
        self._mapa_empresas_salvas.clear()
        ativo = config.chave_banco_perfil(self.empresa)
        linhas = {}
        for item in self.empresa.empresas_salvas:
            if not isinstance(item, dict):
                continue
            perfil = config.chave_perfil_salvo(item)
            if perfil in self._mapa_empresas_salvas:
                continue
            self._mapa_empresas_salvas[perfil] = item
            linhas[perfil] = (
                item.get("nome_fantasia") or item.get("razao_social") or "Empresa",
                config.formatar_cnpj(item.get("cnpj") or ""), item.get("conector_id") or "",
            )
        for perfil, valores in linhas.items():
            nome, cnpj, conector = valores
            iguais = [p for p, linha in linhas.items() if linha == valores]
            if len(iguais) > 1:
                destinos = {p: _destino_empresa(self._mapa_empresas_salvas[p].get("erp_url") or "") for p in iguais}
                destino = destinos[perfil]
                repetidos = sorted(p for p in iguais if destinos[p] == destino)
                if len(repetidos) > 1:
                    destino = f"{repetidos.index(perfil) + 1} · {destino}"
                nome = f"{destino} · {nome}"
            grade.insert("", "end", iid=perfil, values=(nome, cnpj, conector))
        if not grade.exists(ativo):
            grade.insert("", 0, iid=ativo, values=(
                self.empresa.nome_fantasia or self.empresa.razao_social or "Conexão local",
                config.formatar_cnpj(self.empresa.cnpj), self.empresa.conector_id,
            ))
        grade.selection_set(ativo)
        grade.focus(ativo)
        grade.yview_moveto(posicao)
        grade.see(ativo)

    def _formulario_empresa(self, nova: bool) -> None:
        if self._editor_aberto():
            return
        jan = JanelaCadastro(self, "Nova empresa" if nova else "Editar conexão", self.grade_empresas, 610)
        jan.campo("erp_url", "Endereço do ERP", self.empresa.erp_url, 0, obrigatorio=True)
        jan.campo("conector_id", "Conector", self.empresa.conector_id, 1, obrigatorio=True)
        chave_salva = not nova and bool(self._ler_chave_ativa())
        jan.campo("chave", "Chave da API (obrigatória para conectar ao ERP)", "", 2, obrigatorio=True, show="•")
        jan.campo("pasta_mockup", "Pasta dos CSV (obrigatória para importar de outra pasta)",
                  "" if nova else self.empresa.pasta_mockup, 3, obrigatorio=True, style="ObrigatorioMono.TEntry")
        auto = tk.BooleanVar(jan, value=False if nova else self.empresa.envio_automatico)
        jan.variaveis["auto"] = auto
        jan.campo("intervalo_min", "Intervalo em minutos", str(self.empresa.intervalo_min), 4)
        ttk.Checkbutton(jan.corpo, text="Enviar automaticamente", variable=auto,
                        style="Card.TCheckbutton").grid(row=10, column=0, sticky="w", padx=6, pady=6)
        ajuda = ttk.Label(jan.corpo, style="CardApoio.TLabel", wraplength=jan.largura - 72)
        ajuda.grid(row=11, sticky="w", padx=6, pady=6)

        def mesmo_destino() -> bool:
            return (
                not nova and jan.variaveis["erp_url"].get().strip() == self.empresa.erp_url
                and jan.variaveis["conector_id"].get().strip() == self.empresa.conector_id
            )

        def tem_chave() -> bool:
            return bool(jan.variaveis["chave"].get().strip()) or (chave_salva and mesmo_destino())

        def acao() -> str:
            dica = "Se não indicar uma pasta, o simulador usará a pasta padrão (mockup-data)."
            if mesmo_destino() and chave_salva:
                dica = "Deixe a chave vazia para manter a chave salva neste destino. " + dica
            ajuda.config(text=dica)
            if tem_chave():
                return "Salvar e conectar"
            return "Salvar configurações" if mesmo_destino() else "Abrir rascunho"

        def atualizar_acao(*_) -> None:
            if not nova and self.empresa.envio_automatico and (not mesmo_destino() or jan.variaveis["chave"].get().strip()):
                auto.set(False)
            jan.bt_gravar.config(text=acao())

        def salvar() -> None:
            if not jan.perfil_ativo():
                return
            dados = jan.valores()
            for nome in ("erp_url", "conector_id"):
                if not dados[nome].strip():
                    messagebox.showwarning("Conexão", "Preencha o endereço do ERP e o conector.", parent=jan)
                    jan.focar(jan.entradas[nome])
                    return
            if _intervalo_envio(dados["intervalo_min"]) is None:
                messagebox.showwarning("Intervalo inválido", "Informe um número inteiro de minutos a partir de 1.", parent=jan)
                jan.focar(jan.entradas["intervalo_min"])
                return
            if dados["auto"] and not tem_chave():
                messagebox.showwarning("Conexão", "Informe a chave da API para usar o envio automático.", parent=jan)
                jan.focar(jan.entradas["chave"])
                return
            for nome, var in self.vars.items():
                var.set(dados[nome])
            self.var_chave.set(dados["chave"])
            self.var_envio_auto.set(dados["auto"])
            jan.fechar()
            self._salvar_empresa(nova=nova)

        jan.abrir(acao(), salvar, "chave" if nova else "erp_url")
        observadores = [
            (var, var.trace_add("write", atualizar_acao))
            for var in (jan.variaveis["chave"], jan.variaveis["erp_url"], jan.variaveis["conector_id"])
        ]

        def liberar(evento) -> None:
            if evento.widget is jan:
                for var, identificador in observadores:
                    var.trace_remove("write", identificador)
                jan.variaveis["chave"].set("")

        jan.bind("<Destroy>", liberar)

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
                text="Dados recebidos do Macuxi ERP (somente leitura)."
            )
        else:
            self.lbl_emp_razao.config(text="Sem conexão", fg=TEXTO_APOIO)
            self.lbl_emp_fantasia.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_cnpj.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_uf.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_cidade.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_filiais.config(text="—", fg=TEXTO_APOIO)
            self.lbl_dominio_emp.config(text="—", fg=TEXTO_APOIO)
            self.lbl_emp_origem.config(
                text="Use Nova empresa para conectar uma chave da API."
            )

    def _ao_selecionar_empresa_salva(self) -> None:
        selecionada = self.grade_empresas.selection()
        if not selecionada or selecionada[0] == config.chave_banco_perfil(self.empresa):
            return
        item = self._mapa_empresas_salvas.get(selecionada[0])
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
        estava_automatico = self.automatico
        self.empresa.envio_automatico = False
        self.var_envio_auto.set(False)
        self._aplicar_config_auto()
        config.salvar(self.empresa)
        self._trocar_banco_perfil()
        self._listar_empresas()
        self._atualizar_campos_empresa_erp()
        self._atualizar_rotulo_chave()
        self._atualizar_cabecalhos_modo()
        aviso = f"Empresa ativa: {self.empresa.nome_fantasia or self.empresa.razao_social}."
        if estava_automatico:
            aviso += " Envio automático desligado. Para ativá-lo, use Editar conexão."
        self._mostrar_status_empresa(aviso, nivel="aviso" if estava_automatico else "ok")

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
        self._listar_empresas()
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
            self.faixa_empresa_status.pack(fill="x", pady=(0, 4), before=self.colunas_emp)

    def _atualizar_rotulo_chave(self) -> None:
        chave = self._ler_chave_ativa()
        if chave:
            self.lbl_chave.config(text=f"Chave salva: {config.prefixo(chave)}", foreground=VERDE)
        else:
            self.lbl_chave.config(text="Sem chave", foreground=AMBAR)

    def _atualizar_resumo_base_local(self) -> None:
        if not hasattr(self, "_lbl_cont_cad"):
            return
        for cad, lbl in self._lbl_cont_cad.items():
            lbl.config(text=_fmt_int(self.banco.contar(cad)))
        avisos_legada = self.banco.detectar_base_legada()
        if self.banco.simulacao_anterior():
            self.lbl_resumo_sinc.config(
                text="Formato anterior. Use Carregar pasta CSV… e selecione a pasta mockup-data do pacote atual.",
                foreground=AMBAR,
            )
        elif avisos_legada:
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

    def _salvar_empresa(self, conectar: bool | None = None, *, nova: bool = False) -> None:
        url_anterior = self.empresa.erp_url
        conector_anterior = self.empresa.conector_id
        chave_nova = self.var_chave.get().strip()
        for nome, v in self.vars.items():
            valor = v.get().strip()
            setattr(self.empresa, nome, int(valor) if nome == "intervalo_min" else valor)
        self.empresa.modo_api = config.MODO_REST_V1
        self.empresa.envio_automatico = bool(self.var_envio_auto.get())
        trocou_destino = self.empresa.erp_url != url_anterior or self.empresa.conector_id != conector_anterior
        if nova or trocou_destino or chave_nova:
            self.empresa.empresa_conectada = False
            self.empresa.razao_social = ""
            self.empresa.nome_fantasia = ""
            self.empresa.cnpj = ""
            self.empresa.cidade = ""
            self.empresa.uf = ""
            self.empresa.subdominio_empresa = ""
            self.empresa.filiais_erp = 0
            self._trocar_banco_perfil()
        elif self.empresa.empresa_conectada:
            config.registrar_empresa_salva(self.empresa)
        self._listar_empresas()
        self._atualizar_campos_empresa_erp()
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

        if (nova or trocou_destino) and not chave_nova:
            self._mostrar_status_empresa("Rascunho local aberto.", nivel="ok")
            return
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
        if self._editor_aberto():
            return None
        if (self.vars["erp_url"].get().strip(), self.vars["conector_id"].get().strip()) != (
            self.empresa.erp_url, self.empresa.conector_id,
        ):
            messagebox.showwarning("Perfil da importação", "Salve o endereço e o conector antes de importar os CSVs.")
            return None
        if pasta_forcada is None:
            geracao = self._geracao_perfil
            inicial = str(self.empresa.pasta_csv) if self.empresa.pasta_csv.exists() else str(config.pasta_programa())
            escolhida = filedialog.askdirectory(title="Selecione a pasta com os 8 arquivos CSV", initialdir=inicial)
            if not escolhida or not self._mesmo_perfil(geracao):
                return None
            pasta = Path(escolhida)
        else:
            pasta = Path(pasta_forcada)
        return self._abrir_popup_check_csv(pasta)

    def _abrir_popup_check_csv(self, pasta: Path) -> tk.Toplevel | None:
        geracao = self._geracao_perfil
        try:
            rel = validar_pasta_csv(pasta)
        except (csv.Error, UnicodeError, OSError):
            messagebox.showwarning("Conferência da pasta CSV", "Verifique os arquivos e a codificação UTF-8.", parent=self)
            return None

        jan = tk.Toplevel(self)
        jan.title("Conferência da pasta CSV")
        jan.geometry(f"{min(1020, self.winfo_screenwidth() - 48)}x480")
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
            res = self._importar_csv(pasta, parent=jan, conferencia=rel)
            if res is None:
                faixa_r.config(bg=VERMELHO_BG, highlightbackground=VERMELHO)
                resumo_r.config(text="Importação interrompida. Confira os arquivos e tente novamente.",
                                bg=VERMELHO_BG, fg=VERMELHO)
                return
            self.vars["pasta_mockup"].set(str(pasta))
            self.empresa.pasta_mockup = str(pasta)
            config.salvar(self.empresa)
            novas = sum(r.get("novas", 0) for r in res.values())
            alteradas = sum(r.get("alteradas", 0) for r in res.values())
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

        separar = self.banco.simulacao_anterior()
        acao = "Iniciar nova simulação" if separar else "Confirmar e ir para Endpoints"
        bt_confirmar = ttk.Button(rodape, text=acao, style="Primary.TButton", command=confirmar)
        bt_confirmar.pack(side="left")
        if not rel["ok"]:
            bt_confirmar.state(["disabled"])
        ttk.Button(rodape, text="Escolher outra pasta…", command=escolher_outra).pack(side="left", padx=(6, 0))
        ttk.Button(rodape, text="Fechar", command=jan.destroy).pack(side="left", padx=(6, 0))

        corpo = ttk.Frame(jan, padding=12)
        corpo.pack(fill="both", expand=True)

        if separar:
            ttk.Label(
                corpo, text=("A base anterior fica separada neste computador. O envio automático será desligado.\n"
                             "A conexão continua a mesma. Antes de enviar, escolha uma empresa de simulação vazia no ERP."),
                wraplength=850, justify="left",
            ).pack(fill="x", pady=(0, 8))

        # Faixa resumo verde ou vermelha
        if rel["ok"]:
            bg_r, fg_r = VERDE_BG, VERDE
            txt_r = (
                f"✔ {rel['presentes']}/{rel['total_arquivos']} arquivos validados · "
                f"{_fmt_int(rel['total_validas'])} linhas válidas."
            )
        else:
            bg_r, fg_r = VERMELHO_BG, VERMELHO
            txt_r = (
                f"✖ Conferência bloqueada: {rel['presentes']}/{rel['total_arquivos']} arquivos presentes · "
                f"{_fmt_int(rel['total_erros'])} erro(s) encontrado(s). Corrija os arquivos em vermelho antes de prosseguir."
            )
        faixa_r = tk.Frame(corpo, bg=bg_r, highlightbackground=fg_r, highlightthickness=1)
        faixa_r.pack(fill="x", pady=(0, 10))
        resumo_r = tk.Label(
            faixa_r, text=txt_r, bg=bg_r, fg=fg_r, font=("Segoe UI", 9, "bold"), anchor="w", padx=10, pady=6
        )
        resumo_r.pack(fill="x")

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
        jan.update_idletasks()
        jan.grab_set()
        return jan

    def _reiniciar_sincronizacao(self) -> None:
        if self.rodando:
            messagebox.showwarning("Em andamento", "Pare a sincronização antes de reiniciar o estado local.")
            return
        if not self._confirmar_no_perfil(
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
        intervalo = _intervalo_envio(self.empresa.intervalo_min)
        if intervalo is None:
            self.empresa.envio_automatico = False
            self.var_envio_auto.set(False)
            self._aplicar_config_auto()
            self._mostrar_status_empresa("Envio automático desligado. Corrija o intervalo em Editar conexão.", nivel="aviso")
            return
        self._after_auto_id = self.after(intervalo * 60_000, self._tique)

    def _tique(self) -> None:
        self._after_auto_id = None
        if not self.automatico:
            return
        self._enviar(confirmar=False)
        self._agendar_proximo_envio_auto()

    def _limpar_chave(self) -> None:
        if self._confirmar_no_perfil("Limpar chave", f"Remover a chave guardada para o conector '{self.empresa.conector_id}'?"):
            config.remover_chave(config.chave_banco_perfil(self.empresa))
            if legado := self._perfil_legado_unico():
                config.remover_chave(legado)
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
        elif col in ("sku", "codigo"):
            base = 168
        elif col in ("ncm", "cest", "status", "ambiente"):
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
            text="⚠ Na carga completa, registros ausentes podem ser inativados no ERP. Acima de 30%, é preciso confirmar.",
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
        sx_ep = ttk.Scrollbar(esq, orient="horizontal", command=self.grade_ep.xview)
        self.grade_ep.configure(yscrollcommand=sy_ep.set, xscrollcommand=sx_ep.set)
        self.grade_ep.grid(row=0, column=0, sticky="nsew")
        sy_ep.grid(row=0, column=1, sticky="ns")
        sx_ep.grid(row=1, column=0, sticky="ew")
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
            font=("Segoe UI", 9, "bold"), anchor="w", justify="left", wraplength=520,
        )
        self.lbl_pendencias = tk.Label(
            barra_live, text="Pendências: —", bg=BRANCO, fg=TEXTO_APOIO, font=("Segoe UI", 9), anchor="e",
        )
        self.lbl_pendencias.pack(side="right", padx=(8, 0))
        self.lbl_live_status.pack(side="left", fill="x", expand=True)

        def ajustar_aviso(evento) -> None:
            largura = max(100, evento.width - 6)
            if int(self.lbl_live_status.cget("wraplength")) != largura:
                self.lbl_live_status.configure(wraplength=largura)

        self.lbl_live_status.bind("<Configure>", ajustar_aviso, add="+")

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
            ("operacao", "Operação", 124, 112, "w"),
            ("recurso_rest", "Endpoint", 196, 156, "w"),
            ("http_status", "HTTP", 52, 48, "center"),
            ("status", "Situação", 154, 120, "w"),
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

        # Detalhe da seleção, com aviso neutro para operações não aplicáveis.
        self.faixa_erro_log = tk.Frame(self.painel_log, bg=VERMELHO_BG, highlightbackground=VERMELHO, highlightthickness=1)
        self.lbl_erro_log = tk.Label(
            self.faixa_erro_log, text="", bg=VERMELHO_BG, fg=VERMELHO,
            font=("Segoe UI", 9), anchor="w", justify="left", padx=8, pady=3,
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
            status_ep_txt = "⚠ Trava 30%" if dados.get("estado_lote") == "aguardando_confirmacao" else "⚠ Pendências"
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

    def _limpar_endpoint_selecionado(self) -> None:
        self._endpoint_atual = None
        self._geracao_endpoint = None
        self._exemplo_pagamento = None
        self.bt_exec_ep.state(["disabled"])
        self.lbl_ep_meta.config(text="")
        self.lbl_ep_url.config(text="")
        self.var_ep_param1.set("")
        self.var_ep_param2.set("")
        self.var_ep_query.set("")
        self.linha_ep_params.grid_remove()
        self.txt_ep_corpo.config(state="normal")
        self.txt_ep_corpo.delete("1.0", "end")
        self.txt_ep_corpo.config(state="disabled")
        self.q_ep_req.grid_remove()
        self.frame_json.rowconfigure(4, weight=0)
        self._exibir_resultado_endpoint(None)
        self.grade_dados.delete(*self.grade_dados.get_children())
        self.lbl_dados_info.config(text="")
        self._alternar_painel_dir("json", explicito=False)

    def _ao_selecionar_endpoint(self) -> None:
        sel = self.grade_ep.selection()
        spec = ep.ENDPOINTS_POR_ID.get(sel[0]) if sel else None
        if not spec:
            self._limpar_endpoint_selecionado()
            return
        # A atualização de status também dispara TreeviewSelect. Preserve a edição.
        if self._endpoint_atual == spec and self._geracao_endpoint == self._geracao_perfil:
            return
        self._endpoint_atual = spec
        self._geracao_endpoint = None
        self._preencher_painel_json(spec)
        self._geracao_endpoint = self._geracao_perfil
        self.bt_exec_ep.state(["!disabled"])
        self._alternar_painel_dir(self._preferencia_painel_dir, explicito=False)

    def _plano_pagamento(self, sufixo: str) -> ep.PlanoPagamento:
        return ep.planejar_pagamento(
            self._consultas_pagamento.get("forma_pagamento", {}),
            self._consultas_pagamento.get("prazo_pagamento", {}),
            sufixo,
        )

    def _avisar_exemplo_pagamento(self, motivo: str) -> None:
        self.lbl_ep_resp_status.config(text="Exemplo não aplicável", foreground=AMBAR)
        self.txt_ep_resp.config(state="normal")
        self.txt_ep_resp.delete("1.0", "end")
        self.txt_ep_resp.insert("1.0", motivo + "\n\nPara atualizar o exemplo, execute GET /v1/formas-pagamento e "
                                 "GET /v1/prazos-pagamento com os filtros padrão e volte a esta rota. "
                                 "Você também pode informar seu próprio JSON.")
        self.txt_ep_resp.config(state="disabled")

    def _preencher_painel_json(self, spec: ep.EspecificacaoEndpoint) -> None:
        badge_ro = " · Somente leitura" if spec.somente_leitura else ""
        if spec.publico and not spec.escopo:
            meta = f"Acesso público{badge_ro}"
        else:
            esc = spec.escopo or "autenticado"
            mod_txt = f" · Módulo: {spec.modulo}" if spec.modulo else ""
            meta = f"Escopo: {esc}{mod_txt}{badge_ro}"
        self.lbl_ep_meta.config(text=f"{spec.resumo} — {meta}")

        self._exemplo_pagamento = None
        sufixo = uuid4().hex[:12].upper() if spec.exemplo_pagamento else None
        plano = self._plano_pagamento(sufixo) if sufixo else None
        params, query, corpo = ep.gerar_exemplo_endpoint(
            spec, banco=self.banco, conector_id=self.empresa.conector_id, versao_simulador=VERSAO_SIMULADOR,
            sufixo_sim=sufixo, plano_pagamento=plano,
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
        if plano and sufixo:
            self._exemplo_pagamento = (params, query, corpo, sufixo, plano)
            if motivo := plano.motivo_avulso(spec):
                self._avisar_exemplo_pagamento(motivo)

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
        cad = res.spec.cadastro_local
        if cad in ("forma_pagamento", "prazo_pagamento"):
            if not res.spec.eh_leitura:
                self._consultas_pagamento.clear()
            elif not res.spec.parametros_caminho:
                # Resultados por ID, filtrados ou paginados não comprovam disponibilidade.
                self._consultas_pagamento.pop(cad, None)
                query = parse_qs(urlsplit(res.caminho_resolvido).query, keep_blank_values=True)
                dados = res.resposta.json
                if (res.ok and isinstance(dados, dict) and dados.get("tem_mais") is False
                        and not dados.get("proximo_cursor") and query.get("incluir_inativos") == ["true"]
                        and set(query) <= {"limite", "incluir_inativos"}):
                    self._consultas_pagamento[cad] = dados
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
        self._consultas_pagamento.clear()
        self._status_recurso.clear()
        self._status_live_endpoint.clear()
        self._sinal_status = None
        self._atividade_atual = None
        if hasattr(self, "pb_live"):
            self.pb_live["value"] = 0
        self._mostrar_erro_403(None)
        self._mostrar_saude_servidor(None)
        self._exibir_resultado_endpoint(None)
        self._listar_endpoints()
        self._listar_hist()

    # ------------------------------------------------------------------------------------------------------- Painel de Dados (dentro de Endpoints)
    def _listar_dados(self) -> None:
        tipo, chave = self._recurso_dados_atual()
        grade = self.grade_dados
        busca = self.var_busca_dados.get().strip()
        contexto = (self._geracao_perfil, tipo, chave, busca)
        mesma_lista = contexto == getattr(self, "_contexto_lista", None)
        self._contexto_lista = contexto
        selecionados = grade.selection()
        foco = grade.focus()
        x, y = grade.xview()[0], grade.yview()[0]
        grade.delete(*grade.get_children())
        if tipo is None or chave is None:
            return
        centradas = {"ativo", "uf", "conta_como_real"}
        direita = set(k.COLUNAS_MOEDA) | {"saldo", "desconto_maximo_pct", "parcela", "total_parcelas", "caixa_master_quantidade", "oc_quantidade_escala4"}

        def _configurar_colunas(cols_tabela: list[str]) -> None:
            grade["columns"] = cols_tabela
            for c in cols_tabela:
                anc = "center" if c in centradas else ("e" if c in direita else "w")
                larg = self._largura_coluna_dados(c)
                grade.heading(c, text=k.rotulo_coluna(c), anchor=anc)
                grade.column(c, width=larg, minwidth=max(64, larg - 24), anchor=anc, stretch=False)

        if tipo == "local":
            cols = k.colunas(chave)
            _configurar_colunas(cols)
            linhas = self.banco.linhas(chave, busca, 1000)
            for ln in linhas:
                grade.insert("", "end", iid=ln["external_id"], values=[k.valor_exibido(c, ln.get(c)) for c in cols])
            total = self.banco.contar(chave)
            self.painel_dir.config(text=f"Dados — {k.ROTULOS[chave]} ({_fmt_int(total)})")
            txt_info = f"Exibindo {_fmt_int(len(linhas))} de {_fmt_int(total)}" if len(linhas) < total else ""
        else:
            cols = k.COLUNAS_RETORNO[chave]
            _configurar_colunas(cols)
            linhas = self.banco.listar_recebidos(chave, busca, 1000)
            for ln in linhas:
                grade.insert("", "end", iid=str(ln["id"]), values=[k.valor_exibido(c, ln.get(c)) for c in cols])
            total = self.banco.contar_recebidos(chave)
            rec = k.TABELA_PARA_RECURSO_RETORNO[chave]
            rot = str(k.RECURSOS_RETORNO_ERP[rec]["rotulo_curto"])
            sufixo_ro = " · Somente leitura" if chave == "notas_fiscais_erp" else ""
            self.painel_dir.config(text=f"Recebidos do ERP — {rot} ({_fmt_int(total)}){sufixo_ro}")
            txt_info = f"Exibindo {_fmt_int(len(linhas))} de {_fmt_int(total)}" if len(linhas) < total else ""

        if mesma_lista:
            grade.xview_moveto(x)
            grade.yview_moveto(y)
            grade.selection_set([item for item in selecionados if grade.exists(item)])
            if foco and grade.exists(foco):
                grade.focus(foco)
        self._atualizar_tags_selecao_treeview(grade)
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
            return self.banco.obter(chave, sel[0])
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
        partes = ["Ativo: 1 = sim, 0 = não"]
        if any("cents" in c for c in cols_form):
            partes.append("Valores em centavos (2899 = R$ 28,99)")
        if any("data" in c or "validade" in c or "vencimento" in c or "vigencia" in c or c == "previsao_chegada_em" for c in cols_form):
            partes.append("Datas: AAAA-MM-DD")
        if any("codigo_uf" in c or "codigo_municipio" in c for c in cols_form):
            partes.append("IBGE: UF (2d) + município (7d)")
        if any(c in ("categorias_liberadas", "formas_pagamento", "prazos_pagamento", "arvore_catalogo") for c in cols_form):
            partes.append("Listas separadas por |")
        return " · ".join(partes)

    def _fechar_app(self) -> None:
        # O X da janela principal também deve respeitar a ficha ativa.
        if not self._editor_aberto():
            self.destroy()

    def _editor_aberto(self) -> bool:
        for janela in self.winfo_children():
            if isinstance(janela, tk.Toplevel):
                janela.lift()
                return True
        return False

    def _formulario(self, cad: str, linha: dict, novo: bool) -> None:
        if self._editor_aberto():
            return
        campos = [c for c in k.colunas(cad) if c not in ("alterado_em", "referencias_adicionais")]
        obrig = {c.nome for c in k.CAMPOS[cad] if c.obrigatorio} | {"external_id"}
        colunas = 1 if len(campos) < 6 else 2 if len(campos) <= 12 else 3
        titulo = ("Novo registro" if novo else "Editar registro") + " · " + k.ROTULOS[cad]
        origem = self.grade_dados if self._modo_painel_dir == "dados" else self.grade_ep
        jan = JanelaCadastro(self, titulo, origem, {1: 490, 2: 720, 3: 996}[colunas])
        posicao = 0
        for nome in campos:
            valor = linha.get(nome) or ("1" if nome == "ativo" and novo else "")
            texto = k.rotulo_coluna(nome)
            if nome in k.COLUNAS_MOEDA:
                texto += " (centavos)"
            linha_inteira = nome in ("aplicacao", "similares")
            if linha_inteira:
                posicao += -posicao % colunas
            campo = jan.campo(nome, texto, valor, *divmod(posicao, colunas), obrigatorio=nome in obrig)
            if linha_inteira:
                campo.grid_configure(columnspan=colunas)
            posicao += colunas if linha_inteira else 1
            if nome == "external_id" and not novo:
                campo.state(["disabled"])
        rodape = 2 * ((posicao + colunas - 1) // colunas)
        if cad == "produto":
            ttk.Separator(jan.corpo).grid(row=rodape, column=0, columnspan=colunas, sticky="ew", padx=6, pady=8)
            jan.referencias = ReferenciasProduto(jan.corpo, linha.get("referencias_adicionais") or "")
            jan.referencias.grid(row=rodape + 1, column=0, columnspan=colunas, sticky="ew", padx=6, pady=4)
            rodape += 2
        ttk.Label(jan.corpo, text=self._dica_formulario(campos), style="CardApoio.TLabel",
                  wraplength=jan.largura - 72).grid(row=rodape, column=0, columnspan=colunas, sticky="w", pady=6, padx=6)
        enviar = tk.BooleanVar(jan, value=False)
        jan.variaveis["enviar"] = enviar
        ttk.Checkbutton(jan.rodape, text="Enviar também ao ERP agora", variable=enviar).pack(side="right")

        def gravar() -> None:
            if not jan.perfil_ativo():
                return
            valores = jan.valores()
            enviar_agora = valores.pop("enviar")
            dados = {c: valor if c == "referencias_adicionais" else valor.strip() for c, valor in valores.items()}
            if not novo:
                dados["external_id"] = linha["external_id"]
            if not dados["external_id"]:
                messagebox.showwarning("Novo registro", "Informe o código externo.", parent=jan)
                jan.focar(jan.entradas["external_id"])
                return
            if jan.referencias is not None and not jan.referencias.validar():
                return
            _, erros = k.para_registro(cad, dados)
            if erros:
                avisos = []
                for erro in erros:
                    nome, separador, detalhe = erro.partition(": ")
                    avisos.append(k.rotulo_coluna(nome) + separador + detalhe.replace("codigo_uf", "código da UF"))
                if not messagebox.askyesno(
                    "Conferência", "O ERP vai recusar esta linha:\n\n" + "\n".join(avisos) + "\n\nGravar mesmo assim?",
                    parent=jan, default="no",
                ) or not jan.perfil_ativo():
                    return
            try:
                gravado = self.banco.gravar_manual(cad, dados, original=None if novo else linha)
            except ValueError as exc:
                messagebox.showwarning("Não foi possível gravar", str(exc), parent=jan)
                if novo:
                    jan.focar(jan.entradas["external_id"])
                elif cad == "estoque":
                    for nome in ("filial_external_id", "produto_external_id"):
                        if dados[nome] != (linha.get(nome) or ""):
                            jan.focar(jan.entradas[nome])
                            break
                return
            except sqlite3.Error:
                messagebox.showerror("Não foi possível gravar", "Verifique o banco local e tente novamente.", parent=jan)
                return
            if not gravado:
                if novo:
                    messagebox.showwarning(
                        "Código externo em uso", "Use outro código externo ou edite o registro existente.", parent=jan,
                    )
                    jan.entradas["external_id"].focus_set()
                elif messagebox.askyesno(
                    "Registro alterado", "O registro foi alterado ou excluído. Descartar esta edição e recarregar?",
                    parent=jan, default="no",
                ) and jan.perfil_ativo():
                    atual = self.banco.obter(cad, dados["external_id"])
                    jan.fechar()
                    self._listar_dados()
                    if atual:
                        self._formulario(cad, atual, novo=False)
                return

            campos_alt = {c for c, val in dados.items() if (linha.get(c) or "") != val}
            jan.fechar()
            if self._modo_painel_dir == "dados":
                self._listar_dados()
            self._atualizar_resumo_base_local()
            if enviar_agora:
                if novo:
                    self._executar_unitario_post(cad, dados)
                elif campos_alt:
                    self._executar_unitario_patch(cad, dados["external_id"], dados, campos_alt)

        jan.abrir("Gravar", gravar, "external_id" if novo else "ativo")

    def _executar_unitario_post(self, cad: str, dados: dict) -> None:
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return
        if cad in ("forma_pagamento", "prazo_pagamento"):
            self._consultas_pagamento.clear()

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
        if cad in ("forma_pagamento", "prazo_pagamento"):
            self._consultas_pagamento.clear()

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
            geracao = self._geracao_perfil
            motivo = simpledialog.askstring("Cancelar pedido", f"Informe o motivo para cancelar o pedido {ln.get('numero_erp') or ln['id']}:")
            if not motivo or not self._mesmo_perfil(geracao):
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
            if not self._confirmar_no_perfil("Cancelar título", f"Cancelar o título {ref_tit} no ERP?"):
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
        if self._confirmar_no_perfil("Inativar", f"Inativar {ln['external_id']}?"):
            self.banco.inativar(chave, ln["external_id"])
            self._listar_dados()
            if self._ler_chave_ativa():
                cli = self._cliente(exigir_rest=True)
                if cli:
                    if chave in ("forma_pagamento", "prazo_pagamento"):
                        self._consultas_pagamento.clear()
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
        if ln and self._confirmar_no_perfil("Excluir", f"Excluir {ln['external_id']} só do banco simulado?\nPara tirar do ERP, use Inativar."):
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

    def _importar_inicial(self, geracao: int) -> None:
        # A lista e o perfil podem ter mudado enquanto a janela principal abria.
        if (geracao == self._geracao_perfil and self.grab_current() is None and self.empresa.pasta_csv.exists()
                and not any(self.banco.contar(c) for c in k.ORDEM)):
            self._importar_pasta()

    def _importar_pasta(self) -> None:
        pasta = self.empresa.pasta_csv
        if not pasta.exists():
            messagebox.showwarning("Importar", f"Pasta não encontrada: {pasta}")
            return
        res = self._importar_csv(pasta, parent=self)
        if res is None:
            return
        txt = "; ".join(f"{k.ROTULOS[c]}: {r['novas']} novas, {r['alteradas']} alteradas" for c, r in res.items() if r["novas"] or r["alteradas"])
        self._log("Importação da pasta: " + (txt or "nada mudou"))

    def _importar_csv(self, pasta: Path, *, parent, conferencia: dict | None = None) -> dict | None:
        """A carga inicial e a conferência manual usam a mesma importação da pasta inteira."""
        try:
            if conferencia is None:
                ausentes = [f"{cad}.csv" for cad in k.ORDEM if not (pasta / f"{cad}.csv").is_file()]
                if ausentes:
                    raise ValueError(f"Complete a pasta com {', '.join(ausentes)} e tente novamente.")
            elif validar_pasta_csv(pasta) != conferencia:
                raise ValueError("Os arquivos mudaram desde a conferência. Selecione a pasta novamente.")
            if self.rodando:
                raise ValueError("Aguarde a operação em andamento antes de importar.")
            nova_simulacao = self.banco.simulacao_anterior()
            if nova_simulacao:
                if conferencia is None:
                    raise ValueError("Use Carregar pasta CSV… para iniciar uma nova simulação.")
                anterior = self.banco
                self.banco, resultado = anterior.iniciar_simulacao(pasta, conferencia)
                anterior.close()
                self.var_envio_auto.set(False)
                self.empresa.envio_automatico = False
                self._aplicar_config_auto()
                self._trocar_banco_perfil()
            else:
                resultado = self.banco.importar_pasta(pasta)
        except (csv.Error, UnicodeError, OSError):
            motivo = "Verifique os arquivos e a codificação UTF-8."
        except sqlite3.Error:
            motivo = "Verifique o banco local e tente novamente."
        except ValueError as exc:
            motivo = str(exc)
        else:
            ignoradas = sum(r.get("ignoradas", 0) for r in resultado.values())
            if not ignoradas:
                if not nova_simulacao:
                    self._atualizar_resumo_base_local()
                self._listar_dados()
                return resultado
            contagem = "1 linha ignorada" if ignoradas == 1 else f"{_fmt_int(ignoradas)} linhas ignoradas"
            arquivos = ", ".join(f"{cad}.csv" for cad, r in resultado.items() if r.get("ignoradas"))
            motivo = f"{contagem} em {arquivos}. A base anterior foi mantida. Corrija os dados e tente novamente."
        mensagem = f"Importação interrompida. {motivo}"
        self._mostrar_status_empresa(mensagem, nivel="erro")
        self._log(mensagem, erro=True)
        messagebox.showwarning("Importação interrompida", motivo, parent=parent)
        return None

    def _exportar_csv(self) -> None:
        geracao = self._geracao_perfil
        pasta = filedialog.askdirectory(title="Exportar os CSV para…")
        if pasta and self._mesmo_perfil(geracao):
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
            messagebox.showwarning(
                "Chave", "Na aba Empresa, clique em Editar conexão, informe a chave da API e clique em Salvar e conectar.",
            )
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

        # Só o envio manual pode pedir e confirmar uma carga completa.
        carga_completa = confirmar and bool(self.var_carga_completa_bap.get())
        modo_envio = "completo" if carga_completa else "delta"

        if carga_completa:
            ok = messagebox.askyesno(
                "Confirmar carga completa",
                "Confira se a empresa selecionada é exclusiva para a simulação.\n\n"
                "A carga completa envia os 8 cadastros e pode inativar no ERP os registros ausentes.\n\n"
                "Acima de 30%, o ERP exige confirmação. Lotes com recusas não podem ser confirmados aqui.\n\n"
                "Deseja continuar?",
            )
            if not ok:
                return

        if geracao != self._geracao_perfil:
            return
        self._consultas_pagamento.clear()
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
                if res.get("motivo"):
                    self._publicar_evento(("envio_bloqueado", res["motivo"]))
                    return
                self._publicar_evento(("fim_progresso", None))
                if self.sinc.cancelado:
                    self._publicar_evento("Envio interrompido.")
                elif res["parados"]:
                    self._publicar_evento(("log_erro", "Envio com pendências em " + ", ".join(k.ROTULOS[c] for c in res["parados"])))
                else:
                    self._publicar_evento("Envio concluído.")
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
        geracao = self._geracao_endpoint
        if not spec or geracao != self._geracao_perfil or self.grade_ep.selection() != (spec.id,):
            return
        self._alternar_painel_dir("json", explicito=True)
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

        if self._exemplo_pagamento:
            orig_params, orig_query, orig_corpo, sufixo, plano = self._exemplo_pagamento
            if not corpo or (params, query, corpo) == (orig_params, orig_query, orig_corpo):
                motivo = plano.motivo_avulso(spec)
                if not motivo and not corpo:
                    motivo = "Informe o corpo JSON do pagamento."
                if not motivo and self._plano_pagamento(sufixo) != plano:
                    motivo = "As consultas de pagamento mudaram desde a geração do exemplo."
                if motivo:
                    self.banco.registrar_operacao_rest(
                        cadastro=spec.recurso, operacao=f"simulacao_{spec.metodo.lower()}",
                        recurso_rest=spec.id, status="nao_aplicavel", detalhe=motivo,
                    )
                    self._listar_hist()
                    self._avisar_exemplo_pagamento(motivo)
                    return
        if spec.publico:
            chave = self._ler_chave_ativa() or ""
            cli = ClienteApi(self.empresa.erp_url, self.empresa.conector_id, chave, modo_api=config.MODO_REST_V1)
        else:
            cli = self._cliente(exigir_rest=True)
            if not cli:
                return
        if geracao != self._geracao_perfil or self.grade_ep.selection() != (spec.id,):
            return
        consulta = None
        if spec.cadastro_local in ("forma_pagamento", "prazo_pagamento"):
            if not spec.eh_leitura:
                self._consultas_pagamento.clear()
            elif not spec.parametros_caminho:
                # Uma escrita ou consulta mais recente invalida até o GET em andamento.
                consulta = {}
                self._consultas_pagamento[spec.cadastro_local] = consulta
        self.lbl_live_status.config(text=f"↻ Executando {spec.metodo} {spec.caminho_completo}…", fg=AZUL_NOITE)

        caminho_banco = self.banco.caminho

        def rodar() -> None:
            try:
                with Banco(caminho_banco, inicializar=False) as banco_bg:
                    sim = SimuladorEndpoints(banco_bg, cli, ao_erro_403=self._enfileirar_403)
                    res = sim.executar(spec, params=params, query=query, corpo=corpo)
                self._publicar_evento(("endpoint_res", (res, consulta)))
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
        geracao = self._geracao_perfil
        arq = filedialog.asksaveasfilename(
            title="Salvar resposta da NF-e",
            defaultextension=ext,
            filetypes=[("PDF DANFE", "*.pdf")] if ext == ".pdf" else [("XML NF-e", "*.xml")],
        )
        if not arq or not self._mesmo_perfil(geracao):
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
                        try:
                            qtd = banco_bg.pendentes(c, (r.json or {}).get("cursor"), destino=cli.destino)
                        except ValueError:
                            motivo = "conflito de saldo no estoque" if c == "estoque" else f"dados inválidos em {k.ROTULOS[c]}"
                            self._publicar_evento(("pendencias_txt", (f"Pendências: {motivo}", VERMELHO)))
                            return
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

    def _limpar_historico(self) -> None:
        self._geracao_historico = None
        self._historico_atual = []
        self.hist.delete(*self.hist.get_children())
        self._atualizar_detalhe_hist()

    def _listar_hist(self, mostrar_aviso_data: bool = False) -> bool:
        ok_datas, de_dt, ate_dt = self._ler_intervalo_datas_hist(mostrar_aviso=mostrar_aviso_data)
        if not ok_datas:
            self._limpar_historico()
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
        self._geracao_historico = self._geracao_perfil
        self.hist.delete(*self.hist.get_children())
        n_ok = n_alerta = n_erro = n_nao_aplicavel = 0
        for i, h in enumerate(self._historico_atual):
            op_cod = h.get("operacao") or "lote"
            op_rot = ROTULO_OPERACAO.get(op_cod, op_cod)
            status = str(h.get("status") or "")
            http_st = h.get("http_status")
            tag = ""
            if status == "nao_aplicavel":
                status = "Não aplicável"
                n_nao_aplicavel += 1
            elif registro_tem_erro(h):
                if h.get("com_erro") and status in ("aguardando_confirmacao", "concluido_com_erros", "concluido"):
                    status = "Com recusas"
                tag = "erro"
                n_erro += 1
            elif status.startswith("pre_condicao") or status == "aguardando_confirmacao":
                tag = "alerta"
                n_alerta += 1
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
                {"concluido": "Concluído", "aguardando_confirmacao": "A confirmar", "falhou": "Falhou",
                 "concluido_com_erros": "Com erros"}.get(status, status),
                "" if h.get("recebidas") is None else str(h.get("recebidas")),
                "" if h.get("com_erro") is None else str(h.get("com_erro")),
            ]
            self.hist.insert("", "end", iid=str(i), values=valores, tags=(tag,) if tag else ())
        total = len(self._historico_atual)
        if not self.rodando and self._atividade_atual is None:
            resumo_txt = "1 operação" if total == 1 else f"{total} operações"
            if n_ok == total and total:
                resumo_txt += " concluída" if total == 1 else " concluídas"
            elif total:
                resumo_txt += f"  ·  {n_ok} OK  ·  {n_alerta} alerta(s)  ·  {n_erro} erro(s)"
            if n_nao_aplicavel:
                situacao = "não aplicável" if n_nao_aplicavel == 1 else "não aplicáveis"
                resumo_txt += f"  ·  {n_nao_aplicavel} {situacao}"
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
        geracao = self._geracao_perfil
        arq = filedialog.asksaveasfilename(
            title="Exportar log para TXT",
            defaultextension=".txt",
            filetypes=[("Arquivo de texto", "*.txt")],
            initialfile=f"log-simulador-{data_hoje}.txt",
        )
        if not arq or not self._mesmo_perfil(geracao):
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
        if not sel or self._geracao_historico != self._geracao_perfil:
            return None
        try:
            idx = int(sel[0])
        except ValueError:
            return None
        return self._historico_atual[idx] if 0 <= idx < len(self._historico_atual) else None

    def _atualizar_detalhe_hist(self) -> None:
        item = self._item_hist_selecionado()
        if not item:
            self.lbl_erro_log.config(text="")
            if self.faixa_erro_log.winfo_manager() == "grid":
                self.faixa_erro_log.grid_remove()
            if self.bt_confirmar_inativacao.winfo_manager() == "pack":
                self.bt_confirmar_inativacao.pack_forget()
            return

        status = str(item.get("status") or "")
        lote_id = str(item.get("lote_id") or "")
        erros = self.banco.erros(lote_id) if lote_id else []
        tem_erro = bool(erros) or registro_tem_erro(item)
        if status == "aguardando_confirmacao" and lote_id and not tem_erro and not self.banco.lote_com_recusas(lote_id):
            if self.bt_confirmar_inativacao.winfo_manager() != "pack":
                self.bt_confirmar_inativacao.pack(side="left", padx=(6, 0), after=self.bt_limpar_filtros)
        elif self.bt_confirmar_inativacao.winfo_manager() == "pack":
            self.bt_confirmar_inativacao.pack_forget()

        detalhe = str(item.get("detalhe") or "").strip()
        if status == "nao_aplicavel":
            self.faixa_erro_log.config(bg=NEVOA, highlightbackground=AZUL_SUAVE)
            self.lbl_erro_log.config(text=detalhe or "Não aplicável", bg=NEVOA, fg=AZUL_NOITE,
                                     wraplength=max(300, self.painel_log.winfo_width() - 48))
            self.faixa_erro_log.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        elif tem_erro:
            if status == "aguardando_confirmacao":
                total = _fmt_int(int(item.get("com_erro") or len(erros)))
                resumo = f"✖ Carga com {total} recusa(s). Inativação bloqueada. Clique duas vezes para ver os detalhes."
            elif erros:
                e0 = erros[0]
                resumo = (
                    f"✖ {len(erros)} erro(s) por linha — ex.: {e0.get('external_id') or '-'} · "
                    f"{e0.get('campo') or '-'}: {e0.get('mensagem') or e0.get('codigo') or '-'} "
                    f"(duplo clique para ver todos)"
                )
            else:
                resumo = f"✖ {detalhe[:160] or status} (duplo clique para detalhes)"
            self.faixa_erro_log.config(bg=VERMELHO_BG, highlightbackground=VERMELHO)
            self.lbl_erro_log.config(text=resumo, bg=VERMELHO_BG, fg=VERMELHO, wraplength=0)
            self.faixa_erro_log.grid(row=3, column=0, sticky="ew", pady=(4, 0))
        elif self.faixa_erro_log.winfo_manager() == "grid":
            self.faixa_erro_log.grid_remove()

    def _ver_erros(self, _e) -> None:
        item = self._item_hist_selecionado()
        if not item:
            return
        if item.get("status") == "nao_aplicavel":
            messagebox.showinfo("Detalhes · Não aplicável", item.get("detalhe") or "Operação não realizada.")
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
        if not lote_id or registro_tem_erro(item) or self.banco.lote_com_recusas(lote_id):
            return
        cadastro = str(item.get("cadastro") or "")
        geracao = self._geracao_perfil
        token = simpledialog.askstring(
            "Confirmar inativação (trava 30%)",
            f"Lote {lote_id[:12]} em aguardando_confirmacao.\nInforme o token X-Macuxi-Confirmar-Inativacao emitido pelo ERP:",
            show="•",
        )
        if not token or not token.strip() or not self._mesmo_perfil(geracao):
            return
        cli = self._cliente(exigir_rest=True)
        if not cli:
            return
        self._consultas_pagamento.clear()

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
        bloqueio = None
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
                elif tipo == "envio_bloqueado":
                    bloqueio = str(dado)
                    self.pb_live["value"] = 0
                    self._atividade_atual = None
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
                elif tipo == "endpoint_res":
                    if isinstance(dado, tuple):
                        dado, consulta = dado
                        if consulta is not None and self._consultas_pagamento.get(dado.spec.cadastro_local) is not consulta:
                            continue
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
        if bloqueio:
            self._log(bloqueio, erro=True)
        self.after(250, self._ler_fila)


def main() -> None:
    App().mainloop()


if __name__ == "__main__":
    main()
