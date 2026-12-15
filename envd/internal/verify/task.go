package verify

import (
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"

	"github.com/pkg/errors"
	"go.yaml.in/yaml/v3"
)

// Check types.
const (
	TypeSQL      = "sql"
	TypeRedis    = "redis"
	TypeURLMatch = "url_match"
	TypeDOM      = "dom"
	TypeAnswer   = "answer"
)

// Task defines a single benchmark task corresponding to an entry in apps/<app>/tasks/*.yaml.
type Task struct {
	ID          string      `yaml:"id"`
	App         string      `yaml:"app"`
	Fixture     string      `yaml:"fixture"`
	Instruction string      `yaml:"instruction"`
	StartURL    string      `yaml:"start_url"`
	MaxTurns    int         `yaml:"max_turns"`
	Tags        []string    `yaml:"tags"`
	Milestones  []Milestone `yaml:"milestones"`
	Checks      []Check     `yaml:"checks"`
}

// Milestone represents an intermediate milestone for verifier training labels and process rewards.
type Milestone struct {
	ID    string `yaml:"id"`
	Check Check  `yaml:"check"`
}

// Check defines a single verification rule; used fields depend on Type.
type Check struct {
	Type string `yaml:"type"`
	// sql: read-only SQL query executed against the instance schema.
	Query string `yaml:"query,omitempty"`
	// Expected value for sql, redis, or answer checks; sql expects a scalar or 2D array.
	Expect any `yaml:"expect,omitempty"`
	// redis: key name, plus optional field for hash keys.
	Key   string `yaml:"key,omitempty"`
	Field string `yaml:"field,omitempty"`
	// url_match: regex matched against the current page's path?query.
	Pattern string `yaml:"pattern,omitempty"`
	// dom: CSS selector, optionally requiring element text to contain Text; Absent asserts no match.
	Selector string `yaml:"selector,omitempty"`
	Text     string `yaml:"text,omitempty"`
	Absent   bool   `yaml:"absent,omitempty"`
	// answer: comparison mode — contains (default), exact, or number.
	Mode string `yaml:"mode,omitempty"`
}

var taskIDRe = regexp.MustCompile(`^[a-z0-9_]+(\.[a-z0-9_]+)+$`)

// Validate checks that the task definition and all of its checks are complete and valid.
func (t *Task) Validate() error {
	if !taskIDRe.MatchString(t.ID) {
		return errors.Errorf("task id %q must match format like shop.refund.partial_017", t.ID)
	}
	if t.App == "" || t.Fixture == "" || strings.TrimSpace(t.Instruction) == "" {
		return errors.Errorf("%s: app, fixture, and instruction must be non-empty", t.ID)
	}
	if t.MaxTurns <= 0 {
		return errors.Errorf("%s: max_turns must be positive", t.ID)
	}
	if len(t.Checks) == 0 {
		return errors.Errorf("%s: at least one check is required", t.ID)
	}
	seen := map[string]bool{}
	for i, m := range t.Milestones {
		if m.ID == "" || seen[m.ID] {
			return errors.Errorf("%s: milestones[%d] id is empty or duplicated", t.ID, i)
		}
		seen[m.ID] = true
		if m.Check.Type == TypeAnswer {
			return errors.Errorf("%s: milestone %s cannot use answer check", t.ID, m.ID)
		}
		if err := m.Check.validate(); err != nil {
			return errors.Wrapf(err, "%s: milestone %s", t.ID, m.ID)
		}
	}
	for i, c := range t.Checks {
		if err := c.validate(); err != nil {
			return errors.Wrapf(err, "%s: checks[%d]", t.ID, i)
		}
	}
	return nil
}

func (c *Check) validate() error {
	switch c.Type {
	case TypeSQL:
		if !isReadOnlySQL(c.Query) {
			return errors.New("sql check must be a single SELECT query")
		}
		if c.Expect == nil {
			return errors.New("sql check missing expect")
		}
	case TypeRedis:
		if c.Key == "" || c.Expect == nil {
			return errors.New("redis check missing key or expect")
		}
	case TypeURLMatch:
		if _, err := regexp.Compile(c.Pattern); err != nil || c.Pattern == "" {
			return errors.New("url_match check pattern is empty or invalid regex")
		}
	case TypeDOM:
		if c.Selector == "" {
			return errors.New("dom check missing selector")
		}
	case TypeAnswer:
		if c.Expect == nil {
			return errors.New("answer check missing expect")
		}
		if c.Mode != "" && c.Mode != "contains" && c.Mode != "exact" && c.Mode != "number" {
			return errors.Errorf("invalid answer check mode %q", c.Mode)
		}
	default:
		return errors.Errorf("unknown check type %q", c.Type)
	}
	return nil
}

func isReadOnlySQL(q string) bool {
	q = strings.TrimSpace(strings.TrimSuffix(strings.TrimSpace(q), ";"))
	upper := strings.ToUpper(q)
	return (strings.HasPrefix(upper, "SELECT") || strings.HasPrefix(upper, "WITH")) && !strings.Contains(q, ";")
}

// LoadDir loads all *.yaml task files in dir; each file contains a list of tasks.
func LoadDir(dir string) (map[string]*Task, error) {
	files, err := filepath.Glob(filepath.Join(dir, "*.yaml"))
	if err != nil {
		return nil, errors.Wrap(err, "glob task files")
	}
	sort.Strings(files)
	tasks := map[string]*Task{}
	for _, f := range files {
		data, err := os.ReadFile(f)
		if err != nil {
			return nil, errors.Wrapf(err, "read %s", f)
		}
		var list []*Task
		dec := yaml.NewDecoder(strings.NewReader(string(data)))
		dec.KnownFields(true)
		if err := dec.Decode(&list); err != nil {
			return nil, errors.Wrapf(err, "parse %s", f)
		}
		for _, t := range list {
			if err := t.Validate(); err != nil {
				return nil, errors.Wrapf(err, "%s", filepath.Base(f))
			}
			if _, dup := tasks[t.ID]; dup {
				return nil, errors.Errorf("%s: duplicate task id %s", filepath.Base(f), t.ID)
			}
			tasks[t.ID] = t
		}
	}
	return tasks, nil
}
