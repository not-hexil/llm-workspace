// Package rungroup runs tasks with bounded concurrency. Standard library only.
package rungroup

import "context"

// RunAll runs the tasks with at most limit running at once and returns after every started task has returned.
//   - Each task gets a context that is cancelled when any task fails or ctx is cancelled.
//   - It returns the first failure in time (not in slice order). After a failure no new task starts.
//   - A panic in a task counts as a failure: an error whose text contains the panic value.
//   - If ctx is cancelled before all tasks have started and no task failed first, it returns ctx.Err() and
//     starts no more tasks, also while waiting for a free slot.
//   - limit < 1 returns an error and runs nothing. No goroutines are left behind.
func RunAll(ctx context.Context, limit int, tasks []func(context.Context) error) error {
	panic("not implemented")
}
