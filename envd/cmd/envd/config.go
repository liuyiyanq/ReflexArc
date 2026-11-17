package main

import (
	"os"
	"time"

	"github.com/pkg/errors"
	"go.yaml.in/yaml/v3"
)

// Config 是 envd 的配置文件；相对路径以 envd 启动时的工作目录为准（通常是仓库根目录）.
type Config struct {
	GRPCAddr    string        `yaml:"grpc_addr"`
	MetricsAddr string        `yaml:"metrics_addr"`
	MySQLDSN    string        `yaml:"mysql_dsn"`
	RedisAddr   string        `yaml:"redis_addr"`
	ChromePath  string        `yaml:"chrome_path"`
	WorkDir     string        `yaml:"work_dir"`
	LeaseTTL    time.Duration `yaml:"lease_ttl"`
	MaxLease    time.Duration `yaml:"max_lease"`
	StepTimeout time.Duration `yaml:"step_timeout"`
	Pools       []PoolConfig  `yaml:"pools"`
}

// PoolConfig 是一个 fixture 对应的池.
type PoolConfig struct {
	Name     string `yaml:"name"`
	Fixture  string `yaml:"fixture"`
	TasksDir string `yaml:"tasks_dir"`
	// Now 是 fixture 的冻结时间，格式 2006-01-02T15:04:05
	Now         string `yaml:"now"`
	Image       string `yaml:"image"`
	Network     string `yaml:"network"`
	DatabaseURL string `yaml:"database_url"`
	RedisURL    string `yaml:"redis_url"`
	AppPort     string `yaml:"app_port"`
	MinIdle     int    `yaml:"min_idle"`
	MaxSize     int    `yaml:"max_size"`
	RedisDBBase int    `yaml:"redis_db_base"`
}

func loadConfig(path string) (*Config, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, errors.Wrap(err, "read config")
	}
	var cfg Config
	dec := yaml.NewDecoder(bytesReader(data))
	dec.KnownFields(true)
	if err := dec.Decode(&cfg); err != nil {
		return nil, errors.Wrap(err, "parse config")
	}
	if len(cfg.Pools) == 0 {
		return nil, errors.New("config has no pools")
	}
	for i := range cfg.Pools {
		if cfg.Pools[i].AppPort == "" {
			cfg.Pools[i].AppPort = "8000"
		}
	}
	return &cfg, nil
}
