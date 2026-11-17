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

// 判定类型.
const (
	TypeSQL      = "sql"
	TypeRedis    = "redis"
	TypeURLMatch = "url_match"
	TypeDOM      = "dom"
	TypeAnswer   = "answer"
)

// Task 是一个任务定义，对应 apps/<app>/tasks/*.yaml 里的一项.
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

// Milestone 是中间里程碑，供 Verifier 训练标签和过程奖励使用.
type Milestone struct {
	ID    string `yaml:"id"`
	Check Check  `yaml:"check"`
}

// Check 是一项判定；不同类型用到的字段不同.
type Check struct {
	Type string `yaml:"type"`
	// sql：查询语句，在实例库上只读执行
	Query string `yaml:"query,omitempty"`
	// sql / redis / answer 的期望值；sql 可以是标量或二维数组
	Expect any `yaml:"expect,omitempty"`
	// redis：键名，哈希类型再给 field
	Key   string `yaml:"key,omitempty"`
	Field string `yaml:"field,omitempty"`
	// url_match：对当前页面的 path?query 做正则匹配
	Pattern string `yaml:"pattern,omitempty"`
	// dom：选择器，可选要求元素文字包含 Text；Absent 为真时要求元素不存在
	Selector string `yaml:"selector,omitempty"`
	Text     string `yaml:"text,omitempty"`
	Absent   bool   `yaml:"absent,omitempty"`
	// answer：比较方式 contains（默认）/ exact / number
	Mode string `yaml:"mode,omitempty"`
}

var taskIDRe = regexp.MustCompile(`^[a-z0-9_]+(\.[a-z0-9_]+)+$`)

// Validate 检查任务定义是否完整、各判定的字段是否齐全.
func (t *Task) Validate() error {
	if !taskIDRe.MatchString(t.ID) {
		return errors.Errorf("task id %q 须形如 shop.refund.partial_017", t.ID)
	}
	if t.App == "" || t.Fixture == "" || strings.TrimSpace(t.Instruction) == "" {
		return errors.Errorf("%s: app、fixture、instruction 都不能为空", t.ID)
	}
	if t.MaxTurns <= 0 {
		return errors.Errorf("%s: max_turns 须为正数", t.ID)
	}
	if len(t.Checks) == 0 {
		return errors.Errorf("%s: 至少要有一项 checks", t.ID)
	}
	seen := map[string]bool{}
	for i, m := range t.Milestones {
		if m.ID == "" || seen[m.ID] {
			return errors.Errorf("%s: milestones[%d] 的 id 为空或重复", t.ID, i)
		}
		seen[m.ID] = true
		if m.Check.Type == TypeAnswer {
			return errors.Errorf("%s: 里程碑 %s 不能用 answer 判定", t.ID, m.ID)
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
			return errors.New("sql 判定须是单条 SELECT 查询")
		}
		if c.Expect == nil {
			return errors.New("sql 判定缺少 expect")
		}
	case TypeRedis:
		if c.Key == "" || c.Expect == nil {
			return errors.New("redis 判定缺少 key 或 expect")
		}
	case TypeURLMatch:
		if _, err := regexp.Compile(c.Pattern); err != nil || c.Pattern == "" {
			return errors.New("url_match 判定的 pattern 为空或不是合法正则")
		}
	case TypeDOM:
		if c.Selector == "" {
			return errors.New("dom 判定缺少 selector")
		}
	case TypeAnswer:
		if c.Expect == nil {
			return errors.New("answer 判定缺少 expect")
		}
		if c.Mode != "" && c.Mode != "contains" && c.Mode != "exact" && c.Mode != "number" {
			return errors.Errorf("answer 判定的 mode %q 不合法", c.Mode)
		}
	default:
		return errors.Errorf("未知判定类型 %q", c.Type)
	}
	return nil
}

func isReadOnlySQL(q string) bool {
	q = strings.TrimSpace(strings.TrimSuffix(strings.TrimSpace(q), ";"))
	upper := strings.ToUpper(q)
	return (strings.HasPrefix(upper, "SELECT") || strings.HasPrefix(upper, "WITH")) && !strings.Contains(q, ";")
}

// LoadDir 读取目录下所有 *.yaml 任务文件；每个文件是一个任务列表.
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
				return nil, errors.Errorf("%s: task id %s 重复", filepath.Base(f), t.ID)
			}
			tasks[t.ID] = t
		}
	}
	return tasks, nil
}
