package main

import (
	"os"
	"time"

	"github.com/pkg/errors"
	"go.yaml.in/yaml/v3"

	"github.com/liuyiyanq/ReflexArc/envd/internal/instance"
)

// Config holds the envd configuration; relative paths are resolved against envd's working directory (typically the repo root).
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
	// When PoolCapacity is zero, pools operate independently; otherwise Redis DBs are assigned from global slots.
	PoolCapacity int `yaml:"pool_capacity"`
	// MaxRedisDB is the upper bound on Redis DB indices available to instances (must be less than Redis's databases setting); defaults to instance.MaxRedisDB.
	MaxRedisDB int          `yaml:"max_redis_db"`
	Pools      []PoolConfig `yaml:"pools"`
}

// PoolConfig defines a pool backed by a single fixture.
type PoolConfig struct {
	Name     string `yaml:"name"`
	Fixture  string `yaml:"fixture"`
	TasksDir string `yaml:"tasks_dir"`
	// Now is the frozen timestamp for the fixture, formatted as 2006-01-02T15:04:05.
	Now         string `yaml:"now"`
	Image       string `yaml:"image"`
	Network     string `yaml:"network"`
	DatabaseURL string `yaml:"database_url"`
	RedisURL    string `yaml:"redis_url"`
	AppPort     string `yaml:"app_port"`
	// When AppCmd is non-empty, this pool launches the app process directly on the host instead of using Docker ({port} is substituted with a free port by envd), with AppDir as the working directory;
	// in this mode, database_url / redis_url must use host-reachable addresses, and image/network are unused.
	AppCmd      []string `yaml:"app_cmd"`
	AppDir      string   `yaml:"app_dir"`
	Reserved    int      `yaml:"reserved"`
	MinIdle     int      `yaml:"min_idle"`
	MaxSize     int      `yaml:"max_size"`
	RedisDBBase int      `yaml:"redis_db_base"`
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
	if cfg.MaxRedisDB == 0 {
		cfg.MaxRedisDB = instance.MaxRedisDB
	}
	if err := cfg.validatePools(); err != nil {
		return nil, err
	}
	return &cfg, nil
}

func (c *Config) validatePools() error {
	if c.PoolCapacity < 0 || c.PoolCapacity > c.MaxRedisDB {
		return errors.Errorf("pool_capacity %d out of range 0..%d", c.PoolCapacity, c.MaxRedisDB)
	}
	reserved := 0
	for _, pc := range c.Pools {
		if c.PoolCapacity == 0 {
			if pc.Reserved != 0 {
				return errors.Errorf("pool %s: reserved requires pool_capacity", pc.Name)
			}
			continue
		}
		if pc.RedisDBBase != 0 {
			return errors.Errorf("pool %s: shared pools use global redis db numbers", pc.Name)
		}
		if pc.MinIdle < 0 || pc.MinIdle > pc.Reserved || pc.Reserved > pc.MaxSize || pc.MaxSize <= 0 || pc.MaxSize > c.PoolCapacity {
			return errors.Errorf("pool %s: require 0 <= min_idle <= reserved <= max_size <= pool_capacity and max_size > 0", pc.Name)
		}
		reserved += pc.Reserved
	}
	if c.PoolCapacity == 0 {
		return checkRedisDBs(c.Pools, c.MaxRedisDB)
	}
	if reserved > c.PoolCapacity {
		return errors.Errorf("reserved slots %d exceed pool_capacity %d", reserved, c.PoolCapacity)
	}
	return nil
}

// checkRedisDBs verifies that each pool's Redis DB range (base+1..base+max_size) stays within bounds and does not overlap.
func checkRedisDBs(pools []PoolConfig, maxDB int) error {
	owner := map[int]string{}
	for _, pc := range pools {
		lo, hi := pc.RedisDBBase+1, pc.RedisDBBase+pc.MaxSize
		if pc.RedisDBBase < 0 || hi > maxDB {
			return errors.Errorf("pool %s: redis db %d..%d out of range 1..%d", pc.Name, lo, hi, maxDB)
		}
		for db := lo; db <= hi; db++ {
			if other, ok := owner[db]; ok {
				return errors.Errorf("pool %s: redis db %d overlaps pool %s", pc.Name, db, other)
			}
			owner[db] = pc.Name
		}
	}
	return nil
}
