package main

import (
	"testing"

	"github.com/stretchr/testify/assert"
)

func Test_checkRedisDBs(t *testing.T) {
	tests := []struct {
		name    string
		pools   []PoolConfig
		maxDB   int
		wantErr bool
	}{
		{name: "adjacent non-overlapping", pools: []PoolConfig{{Name: "a", MaxSize: 8}, {Name: "b", MaxSize: 8, RedisDBBase: 8}}},
		{name: "exact upper bound", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 52}}},
		{name: "exceeds upper bound", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 56}}, wantErr: true},
		{name: "overlapping ranges", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 40}, {Name: "b", MaxSize: 8, RedisDBBase: 45}}, wantErr: true},
		{name: "in bounds with higher maxDB", pools: []PoolConfig{{Name: "a", MaxSize: 128, RedisDBBase: 56}}, maxDB: 255},
		{name: "out of bounds with higher maxDB", pools: []PoolConfig{{Name: "a", MaxSize: 200, RedisDBBase: 56}}, maxDB: 255, wantErr: true},
		{name: "negative base", pools: []PoolConfig{{Name: "a", MaxSize: 1, RedisDBBase: -1}}, wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			maxDB := tt.maxDB
			if maxDB == 0 {
				maxDB = 60
			}
			err := checkRedisDBs(tt.pools, maxDB)
			assert.Equal(t, tt.wantErr, err != nil)
		})
	}
}

func TestConfig_validatePools(t *testing.T) {
	tests := []struct {
		name     string
		capacity int
		pool     PoolConfig
		wantErr  bool
	}{
		{"sum of pool max_size may exceed capacity", 3, PoolConfig{Reserved: 1, MaxSize: 3}, false},
		{"capacity exceeds max Redis DB", 5, PoolConfig{Reserved: 1, MaxSize: 3}, true},
		{"sum of reserved exceeds capacity", 3, PoolConfig{Reserved: 2, MaxSize: 2}, true},
		{"min_idle exceeds reserved", 3, PoolConfig{Reserved: 1, MinIdle: 2, MaxSize: 3}, true},
		{"reserved exceeds max_size", 3, PoolConfig{Reserved: 2, MaxSize: 1}, true},
		{"shared mode forbids redis_db_base", 3, PoolConfig{MaxSize: 2, RedisDBBase: 1}, true},
		{"independent mode forbids reserved", 0, PoolConfig{Reserved: 1, MaxSize: 2}, true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			cfg := Config{PoolCapacity: tt.capacity, MaxRedisDB: 4, Pools: []PoolConfig{tt.pool, tt.pool}}
			err := cfg.validatePools()
			assert.Equal(t, tt.wantErr, err != nil)
		})
	}
}
