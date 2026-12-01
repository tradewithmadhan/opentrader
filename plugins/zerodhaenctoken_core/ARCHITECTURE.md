# Architecture — `zerodha-enctoken` plugin

One OpenTrader plugin, three swappable source modules and a thin protocol core. All diagrams are
Mermaid; GitHub renders them inline.

## 1. Layers

```mermaid
flowchart TB
    APP["OpenTrader app<br/>plugin protocol: configure, data.*, broker.*,<br/>plugin.prompt / toast / clock"]

    subgraph CORE["plugin.py — core (fixed, 1,536 lines)"]
        GW["Plugin<br/>hello · requests · notifications · toasts · prompts · clock"]
        SRC["Source<br/>composition root + settings + subscription fan-out"]
        INST["Instruments<br/>master CSV cache · continuous futures · search catalog"]
        BAR["bars / symbol_info / quote<br/>history chunking · forming bars"]
    end

    subgraph MODULES["Swappable source modules"]
        BROKER["kiteenctoken.py<br/>Broker · Identity · ZerodhaWS<br/>URLs · caps · auth · orders · books · ticker"]
        NSED["nse.py<br/>Session · Client · NseDataMixin<br/>reports · listings · watchlists · events"]
        META["companymeta.py<br/>CompanyMetaMixin<br/>GitHub metadata JSON · logo URL"]
    end

    APP <-->|JSON-RPC over TCP socket| GW
    GW --> SRC
    SRC --> INST
    SRC --> BAR
    SRC -. inherits .-> BROKER
    SRC -. inherits .-> NSED
    SRC -. inherits .-> META
    SRC -->|stream ticks| BROKER
    BROKER -->|lazy _core()| GW
    NSED -->|lazy _core()| GW
    META -->|lazy _core()| GW
    NSED -->|HTTP session| NSE[("NSE reports<br/>nseindia.in")]
    META -->|daily JSON| GH[("GitHub raw<br/>logos metadata")]
    BROKER -->|REST + binary WS| KITE[("Kite<br/>kite.zerodha.com / ws.kite.trade")]
```

The dashed arrows are Python mixins: `Source(CompanyMetaMixin, NseDataMixin, Broker)`, where `Broker`
combines the broker's `KiteBrokerMixin` and `KiteTransportMixin`.
The thin arrows back to the core are lazy imports (`_core()`) used only for constants and paths, so
the frozen executable has no circular import.

## 2. Module contents

```mermaid
flowchart LR
    subgraph KITE["kiteenctoken.py — swap to change broker"]
        KC["URLs: API · WS · master · profile · history<br/>caps: CHUNK_DAYS · HISTORY_DAYS_MAX<br/>PluginError · AuthError · num"]
        KB["KiteBrokerMixin<br/>enctoken refresh · profile · place/modify/cancel<br/>funds · positions · holdings · order events · state"]
        KW["ZerodhaWS<br/>binary handshake · subscribe · reconnect<br/>tick + depth decoding"]
    end

    subgraph NSE["nse.py — swap to change NSE data"]
        NT["Session / Client<br/>one browser-like HTTP session · REPORTS registry"]
        NB["NseDataMixin<br/>price band · calendars · volume gainers · announcements<br/>newly listed · security lists · F&O · holdings events<br/>listings · history depth · watchlists · corporate events"]
    end

    subgraph CM["companymeta.py — swap to change company source"]
        CB["CompanyMetaMixin<br/>day-stamped profile cache · background worker<br/>published JSON download · per-ticker lookup"]
    end

    KC --> KB --> KW
    NT --> NB
```

`plugin.py` owns no broker URL, no NSE report and no company-source code. Its settings are only the
credential, quote budget, toast position, remote-data URL, poll interval and log switches; segments,
product and history caps are broker constants in `kiteenctoken.py`.

## 3. Startup

```mermaid
sequenceDiagram
    participant App as OpenTrader
    participant P as Plugin / Source
    participant N as nse.py
    participant M as companymeta.py
    participant K as kiteenctoken.py / ZerodhaWS

    App->>P: hello + plugin.configure
    P->>P: apply broker credentials and read protocol settings
    P-->>App: toast "Connected — preparing data"
    par day caches
        P->>K: fetch Kite instrument master (public CSV)
        P->>N: warm NSE report caches
        P->>M: one published company JSON per day
    end
    P-->>App: toast "Pre-data ready"
    P-->>App: data.symbolInfoChanged {} (reload charts / watchlists)
    App->>P: data.subscribe [tickers]
    P->>K: ZerodhaWS subscribe tokens
    K-->>P: ticks / depth
    P-->>App: data.quote / broker.depth
```

## 4. Order flow

```mermaid
sequenceDiagram
    participant App as OpenTrader
    participant Core as plugin.py handle()
    participant K as KiteBrokerMixin
    participant Kit as Kite /oms

    App->>Core: broker.place {ticker, side, type, qty}
    Core->>K: place(p)
    K->>K: canonical ticker → Kite row, units ↔ contracts
    K->>Kit: POST /oms/orders/regular (enctoken, browser headers)
    Kit-->>K: order_id
    K->>K: local order status = placing
    K-->>Core: (id, events)
    Core-->>App: result + broker.event + broker.state
    K->>Kit: poll books → status transitions
```

Unsupported operations (e.g. brackets on an existing position) return a final `-32601`, never a
transient code. Errors: network/429/5xx → `-32005`; unknown symbol → `-32004`.

## 5. What to change for each kind of addition

| Task | File to change |
|---|---|
| Add a broker | new `<broker>.py` exporting `Broker`, `Identity` and the adapter names; change the single `from kiteenctoken import ...` line |
| Add an NSE report/list | `nse.py` `REPORTS` registry + one method in `NseDataMixin` |
| Change company source | replace `companymeta.py` |
| Change protocol behaviour / settings | `plugin.py` only |
| Change a bundled indicator | `scripts/*.js` |
