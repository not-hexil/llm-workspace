package rungroup

import (
	"context"
	"errors"
	"fmt"
	"sync"
)

func RunAll(ctx context.Context, limit int, tasks []func(context.Context) error) error {
	if limit < 1 { return errors.New("limit must be >= 1") }
	c, cancel := context.WithCancel(ctx)
	defer cancel()
	var wg sync.WaitGroup
	var once sync.Once
	var first error
	fail := func(err error) { once.Do(func() { first = err; cancel() }) }
	sem := make(chan struct{}, limit)
	for _, t := range tasks {
		select {
		case <-c.Done():
		case sem <- struct{}{}:
		}
		if c.Err() != nil { fail(ctx.Err()); break }
		wg.Add(1)
		go func() {
			defer wg.Done()
			defer func() { <-sem }()
			defer func() { if p := recover(); p != nil { fail(fmt.Errorf("panic: %v", p)) } }()
			if err := t(c); err != nil { fail(err) }
		}()
	}
	wg.Wait()
	return first
}
