package verify

import (
	"context"
	"fmt"
	"math"
	"net/url"
	"regexp"
	"strconv"
	"strings"

	"github.com/pkg/errors"

	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
)

// SQLRunner runs read-only queries against an instance schema and returns stringified rows.
type SQLRunner interface {
	Query(ctx context.Context, query string) ([][]string, error)
}

// KVReader reads from an instance's Redis; ok is false when the key or field does not exist.
type KVReader interface {
	Get(ctx context.Context, key, field string) (value string, ok bool, err error)
}

// PageReader reads the current page URL and runs selector assertions against the page.
type PageReader interface {
	URL(ctx context.Context) (string, error)
	// Find reports whether an element matching selector exists and contains text (or any text if empty).
	Find(ctx context.Context, selector, text string) (bool, error)
}

// Env exposes instance state accessible to verification; unused backends for a given check may be nil.
type Env struct {
	SQL    SQLRunner
	KV     KVReader
	Page   PageReader
	Answer string
}

// Verify evaluates all checks of a task and returns true only if every check passes.
func Verify(ctx context.Context, t *Task, env Env) (bool, []*envv1.CheckResult) {
	results := make([]*envv1.CheckResult, 0, len(t.Checks))
	success := true
	for i := range t.Checks {
		passed, detail := Evaluate(ctx, &t.Checks[i], env)
		success = success && passed
		results = append(results, &envv1.CheckResult{
			Index: int32(i), Type: t.Checks[i].Type, Passed: passed, Detail: detail,
		})
	}
	return success, results
}

// Milestones evaluates whether each milestone has been reached; returned with every Observe call.
func Milestones(ctx context.Context, t *Task, env Env) []*envv1.MilestoneResult {
	out := make([]*envv1.MilestoneResult, 0, len(t.Milestones))
	for i := range t.Milestones {
		reached, _ := Evaluate(ctx, &t.Milestones[i].Check, env)
		out = append(out, &envv1.MilestoneResult{Id: t.Milestones[i].ID, Reached: reached})
	}
	return out
}

// Evaluate runs a single check; errors are treated as failures with details describing the cause.
func Evaluate(ctx context.Context, c *Check, env Env) (bool, string) {
	passed, detail, err := evaluate(ctx, c, env)
	if err != nil {
		return false, "error: " + err.Error()
	}
	return passed, detail
}

func evaluate(ctx context.Context, c *Check, env Env) (bool, string, error) {
	switch c.Type {
	case TypeSQL:
		if env.SQL == nil {
			return false, "", errors.New("no sql runner")
		}
		rows, err := env.SQL.Query(ctx, c.Query)
		if err != nil {
			return false, "", err
		}
		want := expectRows(c.Expect)
		if rowsEqual(rows, want) {
			return true, "", nil
		}
		return false, fmt.Sprintf("got %v, want %v", rows, want), nil
	case TypeRedis:
		if env.KV == nil {
			return false, "", errors.New("no redis reader")
		}
		v, ok, err := env.KV.Get(ctx, c.Key, c.Field)
		if err != nil {
			return false, "", err
		}
		want := scalarString(c.Expect)
		if ok && valuesEqual(v, want) {
			return true, "", nil
		}
		if !ok {
			return false, "key not found", nil
		}
		return false, fmt.Sprintf("got %q, want %q", v, want), nil
	case TypeURLMatch:
		if env.Page == nil {
			return false, "", errors.New("no page")
		}
		raw, err := env.Page.URL(ctx)
		if err != nil {
			return false, "", err
		}
		target := raw
		if u, err := url.Parse(raw); err == nil {
			target = u.RequestURI()
		}
		re, err := regexp.Compile(c.Pattern)
		if err != nil {
			return false, "", err
		}
		if re.MatchString(target) {
			return true, "", nil
		}
		return false, "url " + target, nil
	case TypeDOM:
		if env.Page == nil {
			return false, "", errors.New("no page")
		}
		found, err := env.Page.Find(ctx, c.Selector, c.Text)
		if err != nil {
			return false, "", err
		}
		if found != c.Absent {
			return true, "", nil
		}
		if c.Absent {
			return false, "element present", nil
		}
		return false, "element not found", nil
	case TypeAnswer:
		ok := answerMatches(env.Answer, scalarString(c.Expect), c.Mode)
		if ok {
			return true, "", nil
		}
		return false, fmt.Sprintf("answer %q", truncate(env.Answer, 80)), nil
	default:
		return false, "", errors.Errorf("unknown check type %q", c.Type)
	}
}

// expectRows normalizes a YAML expected value into a 2D string table; scalars become a 1x1 table.
func expectRows(v any) [][]string {
	switch x := v.(type) {
	case []any:
		rows := make([][]string, 0, len(x))
		for _, r := range x {
			if cols, ok := r.([]any); ok {
				row := make([]string, 0, len(cols))
				for _, c := range cols {
					row = append(row, scalarString(c))
				}
				rows = append(rows, row)
			} else {
				rows = append(rows, []string{scalarString(r)})
			}
		}
		return rows
	default:
		return [][]string{{scalarString(v)}}
	}
}

func rowsEqual(got, want [][]string) bool {
	if len(got) != len(want) {
		return false
	}
	for i := range got {
		if len(got[i]) != len(want[i]) {
			return false
		}
		for j := range got[i] {
			if !valuesEqual(got[i][j], want[i][j]) {
				return false
			}
		}
	}
	return true
}

// valuesEqual compares as strings first, then numerically if both parse as numbers (so DECIMAL "25.00" equals 25).
func valuesEqual(got, want string) bool {
	if got == want {
		return true
	}
	g, err1 := strconv.ParseFloat(got, 64)
	w, err2 := strconv.ParseFloat(want, 64)
	return err1 == nil && err2 == nil && math.Abs(g-w) < 1e-6
}

func scalarString(v any) string {
	switch x := v.(type) {
	case nil:
		return "NULL"
	case string:
		return x
	case bool:
		if x {
			return "1"
		}
		return "0"
	case float64:
		return strconv.FormatFloat(x, 'f', -1, 64)
	default:
		return fmt.Sprint(x)
	}
}

var numberRe = regexp.MustCompile(`-?\d+(?:,\d{3})*(?:\.\d+)?`)

func answerMatches(answer, want, mode string) bool {
	norm := func(s string) string { return strings.Join(strings.Fields(s), " ") }
	switch mode {
	case "exact":
		return norm(answer) == norm(want)
	case "number":
		w, err := strconv.ParseFloat(strings.ReplaceAll(want, ",", ""), 64)
		if err != nil {
			return false
		}
		for _, m := range numberRe.FindAllString(answer, -1) {
			if g, err := strconv.ParseFloat(strings.ReplaceAll(m, ",", ""), 64); err == nil && math.Abs(g-w) < 1e-6 {
				return true
			}
		}
		return false
	default:
		return strings.Contains(norm(answer), norm(want))
	}
}

func truncate(s string, n int) string {
	r := []rune(s)
	if len(r) <= n {
		return s
	}
	return string(r[:n]) + "…"
}
