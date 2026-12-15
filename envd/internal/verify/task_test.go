package verify

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func validTask() Task {
	return Task{
		ID: "shop.refund.partial_017", App: "shop-admin", Fixture: "tpl_shop_v1", Instruction: "Process refund", MaxTurns: 12,
		Checks: []Check{{Type: TypeSQL, Query: "SELECT COUNT(*) FROM refunds", Expect: 1}},
	}
}

func TestTask_Validate(t *testing.T) {
	tests := []struct {
		name    string
		mutate  func(t *Task)
		wantErr bool
	}{
		{name: "valid", mutate: func(*Task) {}},
		{name: "invalid id format", mutate: func(t *Task) { t.ID = "Refund 17" }, wantErr: true},
		{name: "missing instruction", mutate: func(t *Task) { t.Instruction = " " }, wantErr: true},
		{name: "no checks", mutate: func(t *Task) { t.Checks = nil }, wantErr: true},
		{name: "sql not SELECT", mutate: func(t *Task) { t.Checks[0].Query = "DELETE FROM refunds" }, wantErr: true},
		{name: "sql multiple statements", mutate: func(t *Task) { t.Checks[0].Query = "SELECT 1; DROP TABLE refunds" }, wantErr: true},
		{name: "unknown check type", mutate: func(t *Task) { t.Checks[0].Type = "magic" }, wantErr: true},
		{name: "milestone uses answer", mutate: func(t *Task) {
			t.Milestones = []Milestone{{ID: "m", Check: Check{Type: TypeAnswer, Expect: "x"}}}
		}, wantErr: true},
		{name: "duplicate milestone id", mutate: func(t *Task) {
			c := Check{Type: TypeURLMatch, Pattern: "/orders"}
			t.Milestones = []Milestone{{ID: "m", Check: c}, {ID: "m", Check: c}}
		}, wantErr: true},
		{name: "invalid url regex", mutate: func(t *Task) { t.Checks[0] = Check{Type: TypeURLMatch, Pattern: "("} }, wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			task := validTask()
			tt.mutate(&task)
			assert.Equal(t, tt.wantErr, task.Validate() != nil)
		})
	}
}

func TestLoadDir(t *testing.T) {
	const ok = `
- id: shop.ship.basic_001
  app: shop-admin
  fixture: tpl_shop_v1
  instruction: Ship the order
  max_turns: 8
  milestones:
    - id: open_order
      check: {type: url_match, pattern: "^/orders/"}
  checks:
    - {type: sql, query: "SELECT status FROM orders WHERE order_no = '1'", expect: shipped}
`
	tests := []struct {
		name    string
		files   map[string]string
		wantIDs []string
		wantErr bool
	}{
		{name: "valid load", files: map[string]string{"a.yaml": ok}, wantIDs: []string{"shop.ship.basic_001"}},
		{name: "duplicate id", files: map[string]string{"a.yaml": ok, "b.yaml": ok}, wantErr: true},
		{name: "unknown field", files: map[string]string{"a.yaml": ok + "  extra: 1\n"}, wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			dir := t.TempDir()
			for name, content := range tt.files {
				require.NoError(t, os.WriteFile(filepath.Join(dir, name), []byte(content), 0o644))
			}
			tasks, err := LoadDir(dir)
			assert.Equal(t, tt.wantErr, err != nil, "err=%v", err)
			for _, id := range tt.wantIDs {
				assert.Contains(t, tasks, id)
			}
		})
	}
}
