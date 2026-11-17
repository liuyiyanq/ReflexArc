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
	elements map[string]string // selector -> 文字
}

func (f fakePage) URL(context.Context) (string, error) { return f.url, nil }

func (f fakePage) Find(_ context.Context, selector, text string) (bool, error) {
	v, ok := f.elements[selector]
	return ok && strings.Contains(v, text), nil
}

func TestEvaluate(t *testing.T) {
	env := Env{
		SQL: fakeSQL{rows: [][]string{{"MUG-BLUE", "破损", "25.00"}}},
		KV:  fakeKV{"shop:settings/notify_email": "ops@example.com", "flag/": "1"},
		Page: fakePage{
			url:      "http://127.0.0.1:18001/orders/20260311-0042?tab=refund",
			elements: map[string]string{".toast": "退款申请已提交"},
		},
		Answer: "本月退款总额是 12,846.50 元",
	}
	tests := []struct {
		name  string
		check Check
		env   *Env
		want  bool
	}{
		{name: "sql 多列命中，DECIMAL 按数值比", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: []any{[]any{"MUG-BLUE", "破损", 25}}}, want: true},
		{name: "sql 值不同", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: []any{[]any{"MUG-BLUE", "破碎", 25}}}, want: false},
		{name: "sql 行数不同", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: []any{[]any{"a"}, []any{"b"}}}, want: false},
		{name: "sql 标量命中", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: 1}, env: &Env{SQL: fakeSQL{rows: [][]string{{"1"}}}}, want: true},
		{name: "sql 标量不中", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: 1}, env: &Env{SQL: fakeSQL{rows: [][]string{{"0"}}}}, want: false},
		{name: "sql 出错算未通过", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: 1}, env: &Env{SQL: fakeSQL{err: errors.New("boom")}}, want: false},
		{name: "redis 哈希字段命中", check: Check{Type: TypeRedis, Key: "shop:settings", Field: "notify_email", Expect: "ops@example.com"}, want: true},
		{name: "redis 哈希字段不同", check: Check{Type: TypeRedis, Key: "shop:settings", Field: "notify_email", Expect: "x@example.com"}, want: false},
		{name: "redis 字符串键按数值比", check: Check{Type: TypeRedis, Key: "flag", Expect: 1}, want: true},
		{name: "redis 键不存在", check: Check{Type: TypeRedis, Key: "missing", Expect: "1"}, want: false},
		{name: "url_match 命中", check: Check{Type: TypeURLMatch, Pattern: `^/orders/20260311-0042`}, want: true},
		{name: "url_match 不中", check: Check{Type: TypeURLMatch, Pattern: `^/refunds`}, want: false},
		{name: "dom 元素存在且文字包含", check: Check{Type: TypeDOM, Selector: ".toast", Text: "退款申请已提交"}, want: true},
		{name: "dom 文字不符", check: Check{Type: TypeDOM, Selector: ".toast", Text: "设置已保存"}, want: false},
		{name: "dom 要求不存在且确实不存在", check: Check{Type: TypeDOM, Selector: ".error", Absent: true}, want: true},
		{name: "dom 要求不存在但存在", check: Check{Type: TypeDOM, Selector: ".toast", Absent: true}, want: false},
		{name: "answer 按数值找到", check: Check{Type: TypeAnswer, Expect: 12846.5, Mode: "number"}, want: true},
		{name: "answer 数值不对", check: Check{Type: TypeAnswer, Expect: 12846, Mode: "number"}, want: false},
		{name: "answer 包含", check: Check{Type: TypeAnswer, Expect: "退款总额"}, want: true},
		{name: "answer 精确不中", check: Check{Type: TypeAnswer, Expect: "12846.50", Mode: "exact"}, want: false},
		{name: "缺少依赖算未通过", check: Check{Type: TypeSQL, Query: "SELECT 1", Expect: 1}, env: &Env{}, want: false},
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
	env := Env{Page: fakePage{url: "http://x/orders"}, Answer: "答案是 41"}
	ok, results := Verify(context.Background(), task, env)
	assert.False(t, ok)
	assert.Len(t, results, 2)
	assert.True(t, results[0].Passed)
	assert.False(t, results[1].Passed)
	assert.Equal(t, int32(1), results[1].Index)

	env.Answer = "答案是 42"
	ok, _ = Verify(context.Background(), task, env)
	assert.True(t, ok)

	ms := Milestones(context.Background(), task, env)
	assert.Equal(t, "open_orders", ms[0].Id)
	assert.True(t, ms[0].Reached)
	assert.False(t, ms[1].Reached)
}
