/* Offline React 18 Indian Trading Terminal UI (Project 06/30).
 * Contracts align with web/src/contracts.ts and internal/domain/contracts.go.
 */
'use strict';

/**
 * Format an exact integer paise amount as INR string, preserving unknown (null/undefined) values.
 * @param {number | null | undefined} paise
 * @returns {string}
 */
function formatINRPaise(paise) {
  if (paise === null || paise === undefined || Number.isNaN(paise)) {
    return 'Unknown';
  }
  const neg = paise < 0;
  const abs = Math.abs(Math.trunc(paise));
  const rupees = Math.floor(abs / 100);
  const rem = String(abs % 100).padStart(2, '0');
  const formatted = new Intl.NumberFormat('en-IN').format(rupees);
  return (neg ? '-₹' : '₹') + formatted + '.' + rem;
}

/**
 * Determine if a price-dependent paper action is allowed for a quote.
 * Stale or unknown quotes ALWAYS disable price-dependent paper actions.
 * @param {import('../src/contracts').QuoteView | null | undefined} quote
 * @returns {{ enabled: boolean, reason: string }}
 */
function evaluateQuoteActionability(quote) {
  if (!quote) {
    return { enabled: false, reason: 'No quote loaded for instrument' };
  }
  if (!quote.price_dependent_actions_enabled || quote.freshness === 'STALE' || quote.freshness === 'UNKNOWN') {
    return {
      enabled: false,
      reason: quote.stale_reason || ('Quote is ' + quote.freshness + '; price-dependent paper actions disabled'),
    };
  }
  return { enabled: true, reason: '' };
}

/**
 * Pure state-transition helper ensuring switching accounts clears all previous account holdings,
 * positions, watchlist, blotter, previews, and receipts so positions never leak across accounts.
 */
function buildAccountSwitchResetState(nextAccountId) {
  return {
    accountId: nextAccountId,
    watchlist: null,
    quotes: [],
    portfolio: null,
    blotter: [],
    audit: [],
    preview: null,
    receipt: null,
    error: '',
  };
}

// Export pure helpers when imported in Node tests.
if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    formatINRPaise,
    evaluateQuoteActionability,
    buildAccountSwitchResetState,
  };
}

if (typeof window !== 'undefined' && typeof React !== 'undefined' && typeof ReactDOM !== 'undefined') {
  const h = React.createElement;
  const { useState, useEffect, useRef, useCallback } = React;

  async function apiFetch(path, options) {
    const res = await fetch('/api/v1/' + path, Object.assign({ credentials: 'same-origin' }, options || {}));
    const data = await res.json();
    if (!res.ok) {
      const msg = (data && data.error && (data.error.code + ': ' + data.error.message)) || 'Request failed';
      const err = new Error(msg);
      err.code = data && data.error ? data.error.code : 'UNKNOWN';
      throw err;
    }
    return data;
  }

  function App() {
    const [authenticated, setAuthenticated] = useState(false);
    const [tokenInput, setTokenInput] = useState('');
    const [authError, setAuthError] = useState('');

    const [accounts, setAccounts] = useState([]);
    const [tradingMode, setTradingMode] = useState('fixture');
    const [accountId, setAccountId] = useState('');
    const [session, setSession] = useState(null);
    const [watchlist, setWatchlist] = useState(null);
    const [quotes, setQuotes] = useState([]);
    const [portfolio, setPortfolio] = useState(null);
    const [blotter, setBlotter] = useState([]);
    const [audit, setAudit] = useState([]);
    const [activeTab, setActiveTab] = useState('watchlist');
    const [wsStatus, setWsStatus] = useState('DISCONNECTED');
    const [bannerError, setBannerError] = useState('');
    const [statusNote, setStatusNote] = useState('');

    // Order ticket state (M3/M4)
    const [selectedInstrument, setSelectedInstrument] = useState('NSE:CASH:FIXCO');
    const [side, setSide] = useState('BUY');
    const [orderType, setOrderType] = useState('LIMIT');
    const [product, setProduct] = useState('CNC');
    const [quantity, setQuantity] = useState('10');
    const [limitPricePaise, setLimitPricePaise] = useState('12550');
    const [orderMode, setOrderMode] = useState('paper');
    const [preview, setPreview] = useState(null);
    const [receipt, setReceipt] = useState(null);
    const [busy, setBusy] = useState(false);

    const wsRef = useRef(null);
    const reconnectTimerRef = useRef(null);
    const reconnectCountRef = useRef(0);

    const loadAccounts = useCallback(async () => {
      const data = await apiFetch('accounts');
      setAccounts(data.accounts || []);
      setTradingMode(data.trading_mode || 'fixture');
      if (data.accounts && data.accounts.length > 0 && !accountId) {
        setAccountId(data.accounts[0].account_id);
      }
      setAuthenticated(true);
    }, [accountId]);

    useEffect(() => {
      loadAccounts().catch(() => {
        setAuthenticated(false);
      });
    }, []);

    const loadAudit = useCallback(async (acctId) => {
      if (!acctId) return;
      try {
        const res = await apiFetch('accounts/' + encodeURIComponent(acctId) + '/audit');
        setAudit(res.events || []);
      } catch (err) {
        setBannerError(err.message);
      }
    }, []);

    const applySnapshot = useCallback((snap) => {
      if (!snap || !snap.account) return;
      setSession(snap.session || null);
      setWatchlist(snap.watchlist || null);
      setQuotes(snap.quotes || []);
      setPortfolio(snap.portfolio || null);
      setBlotter(snap.blotter || []);
      if (snap.watchlist && snap.watchlist.items && snap.watchlist.items.length > 0) {
        const first = snap.watchlist.items[0].instrument_id;
        setSelectedInstrument((prev) =>
          snap.watchlist.items.some((i) => i.instrument_id === prev) ? prev : first
        );
      }
    }, []);

    useEffect(() => {
      if (!authenticated || !accountId) return;
      let cancelled = false;

      // Clear previous account data immediately to prevent cross-account position leakage.
      const reset = buildAccountSwitchResetState(accountId);
      setWatchlist(reset.watchlist);
      setQuotes(reset.quotes);
      setPortfolio(reset.portfolio);
      setBlotter(reset.blotter);
      setAudit(reset.audit);
      setPreview(reset.preview);
      setReceipt(reset.receipt);
      setBannerError('');

      loadAudit(accountId);

      function connect(isReconnect) {
        if (cancelled) return;
        setWsStatus(isReconnect ? 'RECONNECTING' : 'CONNECTING');
        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const url = proto + '//' + window.location.host + '/api/v1/ws?account_id=' +
          encodeURIComponent(accountId) + (isReconnect ? '&reconnect=1' : '');
        const socket = new WebSocket(url);
        wsRef.current = socket;

        socket.onopen = () => {
          if (cancelled) return;
          reconnectCountRef.current = 0;
          setWsStatus('CONNECTED');
        };
        socket.onmessage = (evt) => {
          if (cancelled) return;
          try {
            const msg = JSON.parse(evt.data);
            if (msg.type === 'snapshot') {
              if (msg.payload && msg.payload.account && msg.payload.account.account_id === accountId) {
                applySnapshot(msg.payload);
              }
            } else if (msg.type === 'quote_update' && msg.payload) {
              setQuotes((prev) => prev.map((q) => (q.instrument_id === msg.payload.instrument_id ? msg.payload : q)));
            } else if (msg.type === 'blotter_update' && msg.payload && msg.account_id === accountId) {
              setBlotter((prev) => {
                const rest = prev.filter((o) => o.order_id !== msg.payload.order_id);
                return [msg.payload, ...rest];
              });
              loadAudit(accountId);
            }
          } catch (_err) {
            setBannerError('Malformed stream frame ignored');
          }
        };
        socket.onclose = () => {
          if (cancelled) return;
          setWsStatus('DISCONNECTED');
          reconnectCountRef.current += 1;
          const delay = Math.min(5000, 750 * reconnectCountRef.current);
          reconnectTimerRef.current = setTimeout(() => connect(true), delay);
        };
      }

      connect(false);

      return () => {
        cancelled = true;
        clearTimeout(reconnectTimerRef.current);
        if (wsRef.current) {
          wsRef.current.close();
          wsRef.current = null;
        }
      };
    }, [authenticated, accountId, applySnapshot, loadAudit]);

    async function handleLogin(e) {
      e.preventDefault();
      setAuthError('');
      try {
        await apiFetch('auth/session', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ token: tokenInput }),
        });
        await loadAccounts();
      } catch (err) {
        setAuthError(err.message);
      }
    }

    const activeAccount = accounts.find((a) => a.account_id === accountId) || null;
    const activeQuote = quotes.find((q) => q.instrument_id === selectedInstrument) || null;
    const activeInstrument = watchlist && watchlist.items
      ? watchlist.items.find((i) => i.instrument_id === selectedInstrument)
      : null;
    const actionability = evaluateQuoteActionability(activeQuote);

    function selectInstrumentForTicket(instId) {
      setSelectedInstrument(instId);
      setPreview(null);
      setReceipt(null);
      const q = quotes.find((item) => item.instrument_id === instId);
      if (q && q.last_traded_price_paise !== null) {
        setLimitPricePaise(String(q.last_traded_price_paise));
      }
    }

    function invalidatePreview() {
      if (preview || receipt) {
        setPreview(null);
        setReceipt(null);
      }
    }

    async function handlePreview(e) {
      e.preventDefault();
      setBusy(true);
      setBannerError('');
      setStatusNote('');
      setReceipt(null);
      try {
        const ticket = {
          schema_version: 'v1',
          account_id: accountId,
          instrument_id: selectedInstrument,
          side,
          order_type: orderType,
          product,
          quantity: Number(quantity),
          limit_price_paise: orderType === 'LIMIT' ? Number(limitPricePaise) : null,
          execution_mode: orderMode,
        };
        const res = await apiFetch('orders/preview', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(ticket),
        });
        setPreview(res);
        loadAudit(accountId);
      } catch (err) {
        setBannerError(err.message);
      } finally {
        setBusy(false);
      }
    }

    async function handleApprove() {
      if (!preview) return;
      setBusy(true);
      setBannerError('');
      try {
        const res = await apiFetch('orders/approve', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            preview_id: preview.preview_id,
            account_id: accountId,
            approved_by: 'terminal-ui-operator',
          }),
        });
        setReceipt(res);
        setStatusNote('Approval receipt ' + res.receipt_id + ' sealed. Terms are now immutable.');
        loadAudit(accountId);
      } catch (err) {
        setBannerError(err.message);
      } finally {
        setBusy(false);
      }
    }

    async function handleSubmitOrder() {
      if (!receipt) return;
      setBusy(true);
      setBannerError('');
      try {
        const res = await apiFetch('orders/submit', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            receipt_id: receipt.receipt_id,
            ticket: receipt.immutable_terms,
          }),
        });
        setStatusNote('Paper order ' + res.order_id + ' recorded (' + res.status + ').');
        setPreview(null);
        setReceipt(null);
        loadAudit(accountId);
      } catch (err) {
        setBannerError(err.message);
      } finally {
        setBusy(false);
      }
    }

    async function handleCancelOrder(orderId) {
      setBusy(true);
      setBannerError('');
      try {
        await apiFetch('orders/' + encodeURIComponent(orderId) + '/cancel', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ account_id: accountId }),
        });
        setStatusNote('Order ' + orderId + ' canceled.');
        loadAudit(accountId);
      } catch (err) {
        setBannerError(err.message);
      } finally {
        setBusy(false);
      }
    }

    if (!authenticated) {
      return h('main', { id: 'main-workspace', className: 'auth-gate' },
        h('h1', null, 'Indian Trading Terminal'),
        h('p', null, 'Synthetic / paper-only terminal. Live broker writes are permanently disabled.'),
        h('form', { onSubmit: handleLogin },
          h('label', { htmlFor: 'session-token' }, 'Terminal Session Token'),
          h('input', {
            id: 'session-token',
            type: 'password',
            value: tokenInput,
            onChange: (e) => setTokenInput(e.target.value),
            placeholder: 'Enter TERMINAL_AUTH_TOKEN',
            required: true,
            style: { width: '100%', marginTop: '0.4rem', marginBottom: '0.8rem' },
          }),
          h('button', { type: 'submit', className: 'primary' }, 'Connect Authenticated Session')
        ),
        authError && h('p', { role: 'alert', className: 'banner error', style: { marginTop: '0.75rem' } }, authError)
      );
    }

    return h(React.Fragment, null,
      h('header', { className: 'topbar' },
        h('div', { className: 'brand' },
          h('span', { className: 'brand-badge', 'aria-hidden': 'true' }, 'IN-TT'),
          h('strong', null, 'Indian Trading Terminal'),
          h('span', { className: 'pill PAPER' }, 'MODE: ' + tradingMode.toUpperCase() + ' · NO LIVE WRITES')
        ),
        h('div', { className: 'status-bar' },
          h('label', { htmlFor: 'account-selector' }, 'Account: '),
          h('select', {
            id: 'account-selector',
            'aria-label': 'Select linked broker account',
            value: accountId,
            onChange: (e) => setAccountId(e.target.value),
          }, accounts.map((a) =>
            h('option', { key: a.account_id, value: a.account_id },
              a.display_name + ' (' + a.client_code_masked + ')'
            )
          )),
          session && h('span', { className: 'pill ' + session.state, 'aria-live': 'polite' },
            'NSE/BSE ' + session.state + ' · ' + session.local_time_ist
          ),
          h('span', { className: 'pill ' + wsStatus, 'aria-live': 'polite' },
            'Stream: ' + wsStatus
          ),
          h('a', {
            href: '/api/v1/reports/session?account_id=' + encodeURIComponent(accountId),
            download: 'synthetic-session-' + accountId + '.json',
            className: 'pill',
            style: { color: 'inherit', textDecoration: 'none' },
          }, 'Download Session JSON')
        )
      ),
      h('main', { id: 'main-workspace', className: 'workspace' },
        wsStatus === 'DISCONNECTED' && h('div', { role: 'alert', className: 'banner error' },
          'Stream disconnected — attempting automatic reconnect and snapshot restoration.'
        ),
        bannerError && h('div', { role: 'alert', className: 'banner error' }, bannerError),
        statusNote && h('div', { role: 'status', 'aria-live': 'polite', className: 'banner' }, statusNote),
        portfolio && portfolio.warnings && portfolio.warnings.length > 0 && h('div', { className: 'banner warn' },
          portfolio.warnings.join(' · ')
        ),
        h('section', { className: 'stats-grid', 'aria-label': 'Account summary metrics' },
          h('div', { className: 'stat-card' },
            h('small', null, 'Available Margin'),
            h('strong', null, formatINRPaise(portfolio && portfolio.available_margin_paise))
          ),
          h('div', { className: 'stat-card' },
            h('small', null, 'Cash Balance'),
            h('strong', null, formatINRPaise(portfolio && portfolio.cash_balance_paise))
          ),
          h('div', { className: 'stat-card' },
            h('small', null, 'Holdings Value'),
            h('strong', null, formatINRPaise(portfolio && portfolio.total_holdings_value_paise))
          ),
          h('div', { className: 'stat-card' },
            h('small', null, 'Unrealized P&L'),
            h('strong', null, formatINRPaise(portfolio && portfolio.total_unrealized_pnl_paise))
          ),
          h('div', { className: 'stat-card' },
            h('small', null, 'Sandbox Capability'),
            h('strong', null, activeAccount && activeAccount.sandbox_supported ? 'Upstox Opt-In' : 'Paper/Fixture Only')
          )
        ),
        h('div', { className: 'layout-grid' },
          h('section', { 'aria-label': 'Market watch, portfolio, and order blotter' },
            h('nav', { className: 'tabs', 'aria-label': 'Terminal views' },
              [
                ['watchlist', 'Market Watch (' + quotes.length + ')'],
                ['portfolio', 'Holdings & Positions'],
                ['blotter', 'Order Blotter (' + blotter.length + ')'],
                ['audit', 'Audit History (' + audit.length + ')'],
              ].map(([key, label]) =>
                h('button', {
                  key,
                  type: 'button',
                  className: activeTab === key ? 'active' : '',
                  'aria-pressed': activeTab === key,
                  onClick: () => setActiveTab(key),
                }, label)
              )
            ),
            activeTab === 'watchlist' && h('div', { className: 'panel' },
              h('div', { className: 'panel-header' },
                h('h2', null, (watchlist && watchlist.name) || 'Market Watch'),
                h('small', null, 'Provenance & freshness evaluated in UTC/IST')
              ),
              h('div', { className: 'table-wrap' },
                h('table', null,
                  h('thead', null, h('tr', null,
                    h('th', { scope: 'col' }, 'Instrument'),
                    h('th', { scope: 'col', className: 'num' }, 'LTP'),
                    h('th', { scope: 'col', className: 'num' }, 'Bid / Ask'),
                    h('th', { scope: 'col' }, 'Freshness'),
                    h('th', { scope: 'col' }, 'Action')
                  )),
                  h('tbody', null, quotes.map((q) => {
                    const act = evaluateQuoteActionability(q);
                    return h('tr', { key: q.instrument_id },
                      h('td', null, h('strong', null, q.symbol), ' ', h('small', null, q.exchange)),
                      h('td', { className: 'num' }, formatINRPaise(q.last_traded_price_paise)),
                      h('td', { className: 'num' }, formatINRPaise(q.bid_paise) + ' / ' + formatINRPaise(q.ask_paise)),
                      h('td', null,
                        h('span', { className: 'pill ' + q.freshness }, q.freshness),
                        q.stale_reason && h('div', { style: { fontSize: '0.74rem', color: '#fca5a5' } }, q.stale_reason)
                      ),
                      h('td', null,
                        h('button', {
                          type: 'button',
                          disabled: !act.enabled,
                          title: act.enabled ? 'Load into paper order ticket' : act.reason,
                          onClick: () => selectInstrumentForTicket(q.instrument_id),
                        }, act.enabled ? 'Paper Ticket' : 'Stale · Blocked')
                      )
                    );
                  }))
                )
              )
            ),
            activeTab === 'portfolio' && h('div', { className: 'panel' },
              h('div', { className: 'panel-header' },
                h('h2', null, 'Holdings (' + ((portfolio && portfolio.holdings.length) || 0) + ') & Positions (' + ((portfolio && portfolio.positions.length) || 0) + ')')
              ),
              h('div', { className: 'table-wrap' },
                h('table', null,
                  h('thead', null, h('tr', null,
                    h('th', { scope: 'col' }, 'Symbol'),
                    h('th', { scope: 'col' }, 'Type'),
                    h('th', { scope: 'col', className: 'num' }, 'Qty'),
                    h('th', { scope: 'col', className: 'num' }, 'Avg Price'),
                    h('th', { scope: 'col', className: 'num' }, 'LTP'),
                    h('th', { scope: 'col', className: 'num' }, 'Unrealized P&L')
                  )),
                  h('tbody', null,
                    ((portfolio && portfolio.holdings) || []).map((row) =>
                      h('tr', { key: 'h-' + row.instrument_id },
                        h('td', null, row.symbol + ' (' + row.exchange + ')'),
                        h('td', null, 'HOLDING'),
                        h('td', { className: 'num' }, String(row.quantity) + (row.t1_quantity ? ' (+' + row.t1_quantity + ' T1)' : '')),
                        h('td', { className: 'num' }, formatINRPaise(row.average_price_paise)),
                        h('td', { className: 'num' }, formatINRPaise(row.last_price_paise)),
                        h('td', { className: 'num' }, formatINRPaise(row.unrealized_pnl_paise))
                      )
                    ),
                    ((portfolio && portfolio.positions) || []).map((row) =>
                      h('tr', { key: 'p-' + row.instrument_id + '-' + row.product },
                        h('td', null, row.symbol + ' (' + row.exchange + ')'),
                        h('td', null, 'POS · ' + row.product),
                        h('td', { className: 'num' }, String(row.net_quantity)),
                        h('td', { className: 'num' }, formatINRPaise(row.average_price_paise)),
                        h('td', { className: 'num' }, formatINRPaise(row.last_price_paise)),
                        h('td', { className: 'num' }, formatINRPaise(row.unrealized_pnl_paise))
                      )
                    )
                  )
                )
              )
            ),
            activeTab === 'blotter' && h('div', { className: 'panel' },
              h('div', { className: 'panel-header' }, h('h2', null, 'Paper & Sandbox Order Blotter')),
              h('div', { className: 'table-wrap' },
                h('table', null,
                  h('thead', null, h('tr', null,
                    h('th', { scope: 'col' }, 'Order ID'),
                    h('th', { scope: 'col' }, 'Instrument'),
                    h('th', { scope: 'col' }, 'Side / Prod'),
                    h('th', { scope: 'col', className: 'num' }, 'Qty'),
                    h('th', { scope: 'col' }, 'Mode'),
                    h('th', { scope: 'col' }, 'Status'),
                    h('th', { scope: 'col' }, 'Action')
                  )),
                  h('tbody', null, blotter.map((o) =>
                    h('tr', { key: o.order_id },
                      h('td', null, o.order_id),
                      h('td', null, o.symbol + ' · ' + o.exchange),
                      h('td', null, o.side + ' ' + o.product),
                      h('td', { className: 'num' }, String(o.quantity)),
                      h('td', null, o.execution_mode),
                      h('td', null, h('span', { className: 'pill ' + o.status }, o.status)),
                      h('td', null,
                        (o.status === 'ACKNOWLEDGED' || o.status === 'SUBMITTED') && h('button', {
                          type: 'button',
                          className: 'danger',
                          disabled: busy,
                          onClick: () => handleCancelOrder(o.order_id),
                        }, 'Cancel')
                      )
                    )
                  ))
                )
              )
            ),
            activeTab === 'audit' && h('div', { className: 'panel' },
              h('div', { className: 'panel-header' }, h('h2', null, 'Redacted Audit Trail')),
              h('div', { className: 'table-wrap' },
                h('table', null,
                  h('thead', null, h('tr', null,
                    h('th', { scope: 'col' }, 'Seq'),
                    h('th', { scope: 'col' }, 'Action'),
                    h('th', { scope: 'col' }, 'Outcome'),
                    h('th', { scope: 'col' }, 'Code'),
                    h('th', { scope: 'col' }, 'Correlation ID')
                  )),
                  h('tbody', null, audit.map((ev) =>
                    h('tr', { key: ev.event_id },
                      h('td', null, '#' + ev.sequence),
                      h('td', null, ev.action),
                      h('td', null, h('span', { className: 'pill ' + ev.outcome }, ev.outcome)),
                      h('td', null, ev.error_code || '—'),
                      h('td', null, ev.correlation_id)
                    )
                  ))
                )
              )
            )
          ),
          h('aside', { className: 'panel', 'aria-label': 'Paper order ticket and risk preview' },
            h('div', { className: 'panel-header' },
              h('h2', null, 'Paper Order Ticket'),
              activeQuote && h('span', { className: 'pill ' + activeQuote.freshness }, activeQuote.freshness)
            ),
            !actionability.enabled && h('div', { role: 'alert', className: 'banner error' },
              'Price-dependent paper action disabled: ' + actionability.reason
            ),
            h('form', { onSubmit: handlePreview },
              h('div', { className: 'form-grid' },
                h('label', null, 'Instrument',
                  h('select', {
                    value: selectedInstrument,
                    onChange: (e) => selectInstrumentForTicket(e.target.value),
                  }, ((watchlist && watchlist.items) || []).map((inst) =>
                    h('option', { key: inst.instrument_id, value: inst.instrument_id },
                      inst.symbol + ' (' + inst.exchange + ')'
                    )
                  ))
                ),
                h('label', null, 'Execution Mode',
                  h('select', {
                    value: orderMode,
                    onChange: (e) => { setOrderMode(e.target.value); invalidatePreview(); },
                  },
                    h('option', { value: 'paper' }, 'paper (simulated)'),
                    h('option', { value: 'fixture' }, 'fixture (deterministic)'),
                    h('option', { value: 'sandbox' }, 'sandbox (Upstox opt-in only)')
                  )
                ),
                h('label', null, 'Side',
                  h('select', {
                    value: side,
                    onChange: (e) => { setSide(e.target.value); invalidatePreview(); },
                  }, h('option', { value: 'BUY' }, 'BUY'), h('option', { value: 'SELL' }, 'SELL'))
                ),
                h('label', null, 'Order Type',
                  h('select', {
                    value: orderType,
                    onChange: (e) => { setOrderType(e.target.value); invalidatePreview(); },
                  }, h('option', { value: 'LIMIT' }, 'LIMIT'), h('option', { value: 'MARKET' }, 'MARKET'))
                ),
                h('label', null, 'Product',
                  h('select', {
                    value: product,
                    onChange: (e) => { setProduct(e.target.value); invalidatePreview(); },
                  }, h('option', { value: 'CNC' }, 'CNC (Delivery)'), h('option', { value: 'MIS' }, 'MIS (Intraday)'))
                ),
                h('label', null, 'Quantity' + (activeInstrument ? ' (lot ' + activeInstrument.lot_size + ')' : ''),
                  h('input', {
                    type: 'number',
                    min: 1,
                    step: activeInstrument ? activeInstrument.lot_size : 1,
                    value: quantity,
                    onChange: (e) => { setQuantity(e.target.value); invalidatePreview(); },
                    required: true,
                  })
                ),
                orderType === 'LIMIT' && h('label', null,
                  'Limit Price (paise' + (activeInstrument ? ', tick ' + activeInstrument.tick_size_paise : '') + ')',
                  h('input', {
                    type: 'number',
                    min: 1,
                    step: activeInstrument ? activeInstrument.tick_size_paise : 5,
                    value: limitPricePaise,
                    onChange: (e) => { setLimitPricePaise(e.target.value); invalidatePreview(); },
                    required: true,
                  })
                )
              ),
              h('div', { className: 'form-actions' },
                h('button', {
                  type: 'submit',
                  className: 'primary',
                  disabled: busy || !actionability.enabled,
                }, '1. Run Risk & Cost Preview')
              )
            ),
            preview && h('div', { className: 'preview-box', 'aria-live': 'polite' },
              h('strong', null, 'Risk Preview ' + preview.preview_id),
              h('dl', null,
                h('dt', null, 'Gross Value'), h('dd', null, formatINRPaise(preview.gross_value_paise)),
                h('dt', null, 'Est. Charges'), h('dd', null, formatINRPaise(preview.charges && preview.charges.total_charges_paise)),
                h('dt', null, 'Required Margin'), h('dd', null, formatINRPaise(preview.margin_required_paise)),
                h('dt', null, 'Post-Trade Margin'), h('dd', null, formatINRPaise(preview.post_trade_margin_paise))
              ),
              h('ul', { className: 'checks-list' }, (preview.risk_checks || []).map((c) =>
                h('li', { key: c.name, className: c.passed ? 'ok' : 'fail' },
                  (c.passed ? '✓ ' : '✗ ') + c.name + ': ' + c.message
                )
              )),
              h('div', { className: 'form-actions' },
                !receipt && h('button', {
                  type: 'button',
                  className: 'primary',
                  disabled: busy || !preview.approval_eligible,
                  onClick: handleApprove,
                }, '2. Seal Immutable Approval'),
                receipt && h('button', {
                  type: 'button',
                  className: 'primary',
                  disabled: busy,
                  onClick: handleSubmitOrder,
                }, '3. Submit Sealed Paper Order')
              )
            )
          )
        )
      )
    );
  }

  const rootEl = document.getElementById('root');
  if (rootEl) {
    ReactDOM.createRoot(rootEl).render(h(App));
  }
}
