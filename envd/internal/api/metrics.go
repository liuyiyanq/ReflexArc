package api

import (
	"context"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"google.golang.org/grpc"
	"google.golang.org/grpc/status"

	"github.com/liuyiyanq/ReflexArc/envd/internal/pool"
)

// Metrics holds the Prometheus metrics exposed by envd.
type Metrics struct {
	acquireWait *prometheus.HistogramVec
	resetTime   *prometheus.HistogramVec
	rpcTime     *prometheus.HistogramVec
}

// NewMetrics registers metrics; pools is keyed by fixture name, and per-state counts and totals are read from each pool on scrape.
func NewMetrics(reg prometheus.Registerer, pools map[string]*pool.Pool) *Metrics {
	m := &Metrics{
		acquireWait: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "envd_acquire_wait_seconds", Help: "Time spent waiting for an idle instance during Reset",
			Buckets: []float64{.001, .01, .05, .1, .5, 1, 2, 5, 10, 30},
		}, []string{"fixture"}),
		resetTime: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "envd_reset_seconds", Help: "Duration of instance state reset (including browser relaunch and readiness check)",
			Buckets: []float64{.05, .1, .2, .5, 1, 2, 5, 10},
		}, []string{"fixture"}),
		rpcTime: prometheus.NewHistogramVec(prometheus.HistogramOpts{
			Name: "envd_rpc_seconds", Help: "gRPC request duration",
			Buckets: []float64{.005, .01, .05, .1, .25, .5, 1, 2, 5, 10, 30},
		}, []string{"method", "code"}),
	}
	reg.MustRegister(m.acquireWait, m.resetTime, m.rpcTime, &poolCollector{pools: pools})
	return m
}

func (m *Metrics) observeAcquire(fixture string, d time.Duration) {
	if m != nil {
		m.acquireWait.WithLabelValues(fixture).Observe(d.Seconds())
	}
}

// ResetObserver returns a callback suitable for instance.Backend.OnReset.
func (m *Metrics) ResetObserver(fixture string) func(time.Duration) {
	return func(d time.Duration) {
		if m != nil {
			m.resetTime.WithLabelValues(fixture).Observe(d.Seconds())
		}
	}
}

// UnaryInterceptor records latency and status code for each RPC.
func (m *Metrics) UnaryInterceptor() grpc.UnaryServerInterceptor {
	return func(ctx context.Context, req any, info *grpc.UnaryServerInfo, h grpc.UnaryHandler) (any, error) {
		start := time.Now()
		resp, err := h(ctx, req)
		if m != nil {
			m.rpcTime.WithLabelValues(info.FullMethod, status.Code(err).String()).Observe(time.Since(start).Seconds())
		}
		return resp, err
	}
}

var (
	instancesDesc = prometheus.NewDesc("envd_pool_instances", "Number of instances in each state", []string{"fixture", "state"}, nil)
	quarantDesc   = prometheus.NewDesc("envd_pool_quarantined_total", "Total number of quarantined instances", []string{"fixture"}, nil)
	expiredDesc   = prometheus.NewDesc("envd_pool_leases_expired_total", "Total number of leases reclaimed due to heartbeat timeout or max duration", []string{"fixture"}, nil)
	recycledDesc  = prometheus.NewDesc("envd_pool_recycled_total", "Total number of completed instance recycles", []string{"fixture"}, nil)
)

type poolCollector struct {
	pools map[string]*pool.Pool
}

func (c *poolCollector) Describe(ch chan<- *prometheus.Desc) {
	ch <- instancesDesc
	ch <- quarantDesc
	ch <- expiredDesc
	ch <- recycledDesc
}

func (c *poolCollector) Collect(ch chan<- prometheus.Metric) {
	for name, p := range c.pools {
		st := p.Stats()
		for _, s := range []pool.State{pool.StateWarming, pool.StateIdle, pool.StateLeased, pool.StateResetting, pool.StateEvicting, pool.StateQuarantined} {
			ch <- prometheus.MustNewConstMetric(instancesDesc, prometheus.GaugeValue, float64(st.ByState[s]), name, string(s))
		}
		ch <- prometheus.MustNewConstMetric(quarantDesc, prometheus.CounterValue, float64(st.Quarantined), name)
		ch <- prometheus.MustNewConstMetric(expiredDesc, prometheus.CounterValue, float64(st.Expired), name)
		ch <- prometheus.MustNewConstMetric(recycledDesc, prometheus.CounterValue, float64(st.Recycled), name)
	}
}
