import { useState, useEffect } from 'react'

const API = import.meta.env.VITE_API_URL ?? ''
const GUEST_USER_ID = 'guest'

function useProducts() {
  const [products, setProducts] = useState([])
  const [refreshKey, setRefreshKey] = useState(0)
  const refetch = () => setRefreshKey((k) => k + 1)
  useEffect(() => {
    let cancelled = false
    fetch(`${API}/products`)
      .then((r) => r.json())
      .then((data) => { if (!cancelled) setProducts(Array.isArray(data) ? data : []) })
      .catch(() => { if (!cancelled) setProducts([]) })
    return () => { cancelled = true }
  }, [refreshKey])
  return [products, refetch]
}

export default function App() {
  const [products, refetchProducts] = useProducts()
  const [myOrders, setMyOrders] = useState([])
  const [busy, setBusy] = useState(null) // 'order' | 'refresh' | 'restock' | null
  const [message, setMessage] = useState(null) // { type: 'ok'|'err', text }

  const clearMessage = () => setMessage(null)

  const placeOrder = async (productId, quantity = 1) => {
    const idempotencyKey = `${GUEST_USER_ID}:${productId}:${Date.now()}`
    setMessage(null)
    setBusy('order')
    try {
      const r = await fetch(`${API}/orders`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: GUEST_USER_ID,
          product_id: productId,
          quantity,
          idempotency_key: idempotencyKey,
        }),
      })
      const data = await r.json()
      if (r.status === 202 && data.order_id) {
        const newOrderId = data.order_id
        setMyOrders((prev) => [{ orderId: newOrderId, details: null }, ...prev])
        setMessage({ type: 'ok', text: `Order #${newOrderId} placed` })
        // Fetch status from backend immediately so it shows (queued, etc.)
        fetchOrderStatus(newOrderId)
      } else if (r.status === 409) {
        setMessage({ type: 'err', text: data.message || 'Sold out' })
      } else {
        setMessage({ type: 'err', text: data.message || 'Order failed' })
      }
    } catch (e) {
      setMessage({ type: 'err', text: 'Network error' })
    } finally {
      setBusy(null)
    }
  }

  const fetchOrderStatus = async (orderId) => {
    try {
      const r = await fetch(`${API}/orders/${orderId}`)
      const data = await r.json()
      // Only use response as details when backend returned an order with status
      const details = r.ok && data.status != null ? data : { status: data.error === 'not_found' ? 'not_found' : null }
      setMyOrders((prev) =>
        prev.map((o) => (o.orderId === orderId ? { ...o, details } : o))
      )
    } catch (_) {}
  }

  const refreshAllOrderStatuses = async () => {
    setBusy('refresh')
    for (const o of myOrders) {
      await fetchOrderStatus(o.orderId)
    }
    setBusy(null)
  }

  // Poll backend for orders still queued or processing so status updates automatically
  useEffect(() => {
    const pending = myOrders.filter(
      (o) =>
        o.details?.status === 'queued' ||
        o.details?.status === 'processing' ||
        o.details?.status == null
    )
    if (pending.length === 0) return
    const t = setInterval(() => {
      pending.forEach((o) => fetchOrderStatus(o.orderId))
    }, 2000)
    return () => clearInterval(t)
  }, [myOrders])

  const restockInventory = async () => {
    setMessage(null)
    setBusy('restock')
    try {
      const r = await fetch(`${API}/admin/restock`, { method: 'POST' })
      const data = await r.json()
      if (r.ok) {
        refetchProducts()
        setMessage({ type: 'ok', text: data.message || 'Inventory refilled' })
      } else {
        setMessage({ type: 'err', text: data.message || 'Refill failed' })
      }
    } catch (e) {
      setMessage({ type: 'err', text: 'Network error' })
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      <header style={styles.header}>
        <h1 style={styles.h1}>Flash Sale</h1>
        <button
          type="button"
          style={styles.refillBtn}
          onClick={restockInventory}
          disabled={busy !== null}
          title="Refill inventory when sold out (keeps existing orders)"
        >
          {busy === 'restock' ? '…' : 'Refill inventory'}
        </button>
      </header>

      <nav style={styles.flow}>
        <span style={styles.flowStepActive}>Place order</span>
        <span style={styles.flowArrow}>→</span>
        <span style={styles.flowStep}>Order status</span>
      </nav>

      {message && (
        <div
          style={{
            ...styles.message,
            background: message.type === 'ok' ? 'rgba(0,229,160,0.15)' : 'rgba(255,71,87,0.15)',
            color: message.type === 'ok' ? 'var(--green)' : 'var(--red)',
          }}
          role="alert"
        >
          {message.text}
          <button type="button" style={styles.messageDismiss} onClick={clearMessage} aria-label="Dismiss">×</button>
        </div>
      )}

      {/* Products — Place order on each */}
      <section style={styles.section}>
        <h2 style={styles.sectionTitle}>Products</h2>
        <div style={styles.productGrid}>
          {products.length === 0 && (
            <div style={styles.loading}>Loading products…</div>
          )}
          {products.map((p) => (
            <div key={p.id} style={styles.productCard}>
              <div style={styles.productName}>{p.name}</div>
              <div style={styles.productDesc}>{p.description}</div>
              <div style={styles.productMeta}>{p.stock} in stock</div>
              <button
                type="button"
                style={styles.placeOrderBtn}
                onClick={() => placeOrder(p.id, 1)}
                disabled={busy !== null}
              >
                {busy === 'order' ? '…' : 'Place order'}
              </button>
            </div>
          ))}
        </div>
      </section>

      {/* My orders */}
      <section style={styles.section}>
        <h2 style={styles.sectionTitle}>My orders</h2>
        <p style={styles.muted}>Status is loaded from the backend (queued → processing → confirmed or failed). It updates automatically every 2s for pending orders, or click Refresh.</p>
        <div style={styles.ordersBox}>
          {myOrders.length === 0 ? (
            <p style={styles.muted}>No orders yet. Place an order above.</p>
          ) : (
            <>
              <button
                type="button"
                style={styles.btnSecondary}
                onClick={refreshAllOrderStatuses}
                disabled={busy !== null}
              >
                {busy === 'refresh' ? 'Refreshing…' : 'Refresh all'}
              </button>
              <table style={styles.ordersTable}>
                <thead>
                  <tr>
                    <th style={styles.th}>Order</th>
                    <th style={styles.th}>Status</th>
                    <th style={styles.th}></th>
                  </tr>
                </thead>
                <tbody>
                  {myOrders.map((o) => (
                    <tr key={o.orderId} style={styles.tr}>
                      <td style={styles.td}>#{o.orderId}</td>
                      <td style={styles.tdStatus}><StatusBadge status={o.details?.status} /></td>
                      <td style={styles.td}>
                        <button type="button" style={styles.smallBtn} onClick={() => fetchOrderStatus(o.orderId)}>
                          Refresh
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
        </div>
      </section>
    </>
  )
}

function StatusBadge({ status }) {
  if (status == null) return <span style={styles.statusUnknown}>…</span>
  const s = String(status).toLowerCase()
  const isConfirmed = s === 'confirmed'
  const isFailed = s === 'failed' || s === 'not_found'
  const color = isConfirmed ? 'var(--green)' : isFailed ? 'var(--red)' : 'var(--yellow)'
  return <span style={{ ...styles.statusBadge, color }}>{status}</span>
}

const styles = {
  header: {
    marginBottom: '1rem',
    paddingBottom: '0.75rem',
    borderBottom: '1px solid var(--border)',
    display: 'flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: '0.75rem',
  },
  h1: { fontSize: '1.35rem', fontWeight: 600, margin: 0 },
  refillBtn: {
    marginLeft: 'auto',
    padding: '0.4rem 0.75rem',
    fontSize: '0.85rem',
    background: 'transparent',
    color: 'var(--muted)',
    border: '1px solid var(--border)',
    borderRadius: 4,
    cursor: 'pointer',
  },
  flow: {
    display: 'flex',
    flexWrap: 'wrap',
    alignItems: 'center',
    gap: '0.35rem',
    marginBottom: '1rem',
    fontSize: '0.85rem',
  },
  flowStep: { color: 'var(--muted)' },
  flowStepActive: { color: 'var(--green)', fontWeight: 600 },
  flowArrow: { color: 'var(--border)' },
  message: {
    padding: '0.5rem 0.75rem',
    borderRadius: 6,
    marginBottom: '1rem',
    display: 'flex',
    alignItems: 'center',
    justifyContent: 'space-between',
  },
  messageDismiss: { background: 'none', border: 'none', color: 'inherit', cursor: 'pointer', fontSize: '1.2rem', padding: '0 0.25rem' },
  section: { marginBottom: '1.25rem' },
  sectionTitle: { fontSize: '1rem', fontWeight: 600, margin: '0 0 0.5rem 0' },
  productGrid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: '0.75rem' },
  loading: { color: 'var(--muted)', padding: '0.5rem' },
  productCard: {
    background: 'var(--card)',
    border: '1px solid var(--border)',
    borderRadius: 8,
    padding: '0.75rem',
  },
  productName: { fontWeight: 600, fontSize: '0.95rem' },
  productDesc: { fontSize: '0.8rem', color: 'var(--muted)' },
  productMeta: { fontSize: '0.85rem', marginTop: '0.25rem' },
  placeOrderBtn: {
    fontFamily: 'inherit',
    marginTop: '0.5rem',
    padding: '0.5rem 0.75rem',
    borderRadius: 6,
    border: '1px solid var(--green)',
    background: 'var(--green)',
    color: 'var(--bg)',
    cursor: 'pointer',
    fontWeight: 600,
    fontSize: '0.9rem',
  },
  muted: { color: 'var(--muted)', fontSize: '0.9rem', margin: '0 0 0.5rem 0' },
  ordersBox: { background: 'var(--card)', border: '1px solid var(--border)', borderRadius: 8, padding: '1rem' },
  ordersTable: { width: '100%', borderCollapse: 'collapse', fontSize: '0.9rem' },
  th: { textAlign: 'left', padding: '0.4rem 0.5rem', borderBottom: '1px solid var(--border)', color: 'var(--muted)', fontWeight: 600 },
  tr: { borderBottom: '1px solid var(--border)' },
  td: { padding: '0.4rem 0.5rem' },
  tdStatus: { padding: '0.4rem 0.5rem', fontWeight: 600 },
  smallBtn: {
    fontFamily: 'inherit',
    padding: '0.2rem 0.4rem',
    fontSize: '0.8rem',
    borderRadius: 4,
    border: '1px solid var(--border)',
    background: 'var(--card)',
    color: 'var(--text)',
    cursor: 'pointer',
  },
  statusBadge: { fontWeight: 600 },
  statusUnknown: { color: 'var(--muted)' },
  btnSecondary: {
    fontFamily: 'inherit',
    padding: '0.5rem 0.75rem',
    borderRadius: 6,
    fontWeight: 600,
    border: '1px solid var(--border)',
    background: 'var(--card)',
    color: 'var(--text)',
    cursor: 'pointer',
  },
}
