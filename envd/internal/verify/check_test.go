package verify

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
)

type fakeSQL struct {
	rows [][]string
	err  error
}

func (f fakeSQL) Query(context.Context, string) ([][]string, error) { return f.rows, f.err }

type fakeKV map[string]string

func (f fakeKV) Get(_ context.Context, key, field string) (string, bool, error) {
	v, ok := f[key+"/"+field]
	return v, ok, nil
}

type fakePage struct {
	url      string
	elements map[string]string // selector -> text
}

func (f fakePage) URL(context.Context) (string, error) { return f.url, nil }

func (f fakePage) Find(_ context.Context, selector, text string) (bool, error) {
	v, ok := f.elements[selector]
	return ok && strings.Contains(v, text), nil
}

func TestEvaluate(t *testing.T) {
	env := Env{
		SQL: fakeSQL{rows: [][]string{{"MUG-BLUE", "damaged", "25.00"}}},
		KV:  fakeKV{"shop:settings/notify_email": "ops@example.com", "flag/": "1"},
		Page: fakePage{
			url:      "http://127.0.0.1:18001/orders/20260311-0042?tab=refund",
			elements: map[string]string{".toast": "Refund request submitted"},
		},
		Answer: "Total refunds this month: $12,846.50",
	}
	tests := []struct {
		name  string
		check Check
		env   *Env
		want  bool
	}{
		{name: "sql multi-column match with numeric DECIMAL comparison", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: []any{[]any{"MUG-BLUE", "damaged", 25}}}, want: true},
		{name: "sql value mismatch", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: []any{[]any{"MUG-BLUE", "broken", 25}}}, want: false},
		{name: "sql row count mismatch", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: []any{[]any{"a"}, []any{"b"}}}, want: false},
		{name: "sql scalar match", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: 1}, env: &Env{SQL: fakeSQL{rows: [][]string{{"1"}}}}, want: true},
		{name: "sql scalar mismatch", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: 1}, env: &Env{SQL: fakeSQL{rows: [][]string{{"0"}}}}, want: false},
		{name: "sql error counts as failure", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: 1}, env: &Env{SQL: fakeSQL{err: errors.New("boom")}}, want: false},
		{name: "redis hash field match", check: Check{Type: TypeRedis, Key: "shop:settings", Field: "notify_email", Expect: "ops@example.com"}, want: true},
		{name: "redis hash field mismatch", check: Check{Type: TypeRedis, Key: "shop:settings", Field: "notify_email", Expect: "x@example.com"}, want: false},
		{name: "redis string key numeric match", check: Check{Type: TypeRedis, Key: "flag", Expect: 1}, want: true},
		{name: "redis missing key", check: Check{Type: TypeRedis, Key: "missing", Expect: "1"}, want: false},
		{name: "url_match hit", check: Check{Type: TypeURLMatch, Pattern: `^/orders/20260311-0042`}, want: true},
		{name: "url_match miss", check: Check{Type: TypeURLMatch, Pattern: `^/refunds`}, want: false},
		{name: "dom element present with matching text", check: Check{Type: TypeDOM, Selector: ".toast", Text: "Refund request submitted"}, want: true},
		{name: "dom text mismatch", check: Check{Type: TypeDOM, Selector: ".toast", Text: "Settings saved"}, want: false},
		{name: "dom absent expected and missing", check: Check{Type: TypeDOM, Selector: ".error", Absent: true}, want: true},
		{name: "dom absent expected but present", check: Check{Type: TypeDOM, Selector: ".toast", Absent: true}, want: false},
		{name: "answer numeric match", check: Check{Type: TypeAnswer, Expect: 12846.5, Mode: "number"}, want: true},
		{name: "answer numeric mismatch", check: Check{Type: TypeAnswer, Expect: 12846, Mode: "number"}, want: false},
		{name: "answer contains", check: Check{Type: TypeAnswer, Expect: "Total refunds"}, want: true},
		{name: "answer exact mismatch", check: Check{Type: TypeAnswer, Expect: "12846.50", Mode: "exact"}, want: false},
		{name: "missing backend counts as failure", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: 1}, env: &Env{}, want: false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			e := env
			if tt.env != nil {
				e = *tt.env
			}
			got, detail := Evaluate(context.Background(), &tt.check, e)
			assert.Equal(t, tt.want, got, "detail=%s", detail)
			if !tt.want {
				assert.NotEmpty(t, detail)
			}
		})
	}
}

func TestVerify(t *testing.T) {
	task := &Task{
		Checks: []Check{
			{Type: TypeURLMatch, Pattern: "/orders"},
			{Type: TypeAnswer, Expect: "42"},
		},
		Milestones: []Milestone{
			{ID: "open_orders", Check: Check{Type: TypeURLMatch, Pattern: "/orders"}},
			{ID: "open_refunds", Check: Check{Type: TypeURLMatch, Pattern: "/refunds"}},
		},
	}
	env := Env{Page: fakePage{url: "http://x/orders"}, Answer: "The answer is 41"}
	ok, results := Verify(context.Background(), task, env)
	assert.False(t, ok)
	assert.Len(t, results, 2)
	assert.True(t, results[0].Passed)
	assert.False(t, results[1].Passed)
	assert.Equal(t, int32(1), results[1].Index)

	env.Answer = "The answer is 42"
	ok, _ = Verify(context.Background(), task, env)
	assert.True(t, ok)

	ms := Milestones(context.Background(), task, env)
	assert.Equal(t, "open_orders", ms[0].Id)
	assert.True(t, ms[0].Reached)
	assert.False(t, ms[1].Reached)
}
