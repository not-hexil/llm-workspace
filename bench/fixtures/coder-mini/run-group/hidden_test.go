package rungroup

import (
	"context"
	"errors"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type T = func(context.Context) error

const ms = time.Millisecond

func TestLimitAndAll(t *testing.T) {
	var run, peak, n atomic.Int32
	var ts []T
	for i := 0; i < 30; i++ {
		ts = append(ts, func(context.Context) error {
			if r := run.Add(1); r > peak.Load() { peak.Store(r) }
			time.Sleep(3 * ms); run.Add(-1); n.Add(1); return nil
		})
	}
	if err := RunAll(context.Background(), 4, ts); err != nil || n.Load() != 30 || peak.Load() > 4 || peak.Load() < 2 { t.Fatal(err, n.Load(), peak.Load()) }
	if RunAll(context.Background(), 0, ts) == nil || n.Load() != 30 { t.Fatal("limit 0") }
	if err := RunAll(context.Background(), 3, nil); err != nil { t.Fatal(err) }
}
func TestFirstErrorInTime(t *testing.T) {
	first, late := errors.New("first"), errors.New("late")
	var started, finished atomic.Int32
	w := func(f T) T { return func(c context.Context) error { started.Add(1); defer finished.Add(1); return f(c) } }
	ts := []T{w(func(c context.Context) error { <-c.Done(); time.Sleep(20 * ms); return late }), w(func(context.Context) error { time.Sleep(20 * ms); return first })}
	for i := 0; i < 10; i++ { ts = append(ts, w(func(context.Context) error { return nil })) }
	if err := RunAll(context.Background(), 2, ts); !errors.Is(err, first) { t.Fatal(err) }
	if started.Load() != 2 || finished.Load() != 2 { t.Fatal("started", started.Load(), "finished", finished.Load()) }
}
func TestPanic(t *testing.T) {
	err := RunAll(context.Background(), 2, []T{func(context.Context) error { panic("kaboom 42") }, func(c context.Context) error { <-c.Done(); return nil }})
	if err == nil || !strings.Contains(err.Error(), "kaboom 42") { t.Fatal(err) }
}
func TestParentCancel(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	var n atomic.Int32
	slow := func(context.Context) error { n.Add(1); time.Sleep(60 * ms); return nil }
	time.AfterFunc(15*ms, cancel)
	if err := RunAll(ctx, 1, []T{slow, slow, slow}); !errors.Is(err, context.Canceled) || n.Load() != 1 { t.Fatal(err, n.Load()) }
	if err := RunAll(ctx, 2, []T{slow}); !errors.Is(err, context.Canceled) || n.Load() != 1 { t.Fatal(err, n.Load()) }
}
func TestNoLeak(t *testing.T) {
	before := runtime.NumGoroutine()
	for i := 0; i < 50; i++ { _ = RunAll(context.Background(), 2, []T{func(context.Context) error { return errors.New("x") }, func(context.Context) error { return nil }, func(context.Context) error { return nil }}) }
	time.Sleep(50 * ms)
	if g := runtime.NumGoroutine(); g > before+3 { t.Fatal("goroutines", before, g) }
}
