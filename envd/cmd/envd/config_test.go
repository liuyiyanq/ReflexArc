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
		{name: "相邻不重叠", pools: []PoolConfig{{Name: "a", MaxSize: 8}, {Name: "b", MaxSize: 8, RedisDBBase: 8}}},
		{name: "正好到上限", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 52}}},
		{name: "超过上限", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 56}}, wantErr: true},
		{name: "区间重叠", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 40}, {Name: "b", MaxSize: 8, RedisDBBase: 45}}, wantErr: true},
		{name: "调大上限后不越界", pools: []PoolConfig{{Name: "a", MaxSize: 128, RedisDBBase: 56}}, maxDB: 255},
		{name: "调大上限后仍越界", pools: []PoolConfig{{Name: "a", MaxSize: 200, RedisDBBase: 56}}, maxDB: 255, wantErr: true},
		{name: "base 为负", pools: []PoolConfig{{Name: "a", MaxSize: 1, RedisDBBase: -1}}, wantErr: true},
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
		{"子池上限之和可超过总量", 3, PoolConfig{Reserved: 1, MaxSize: 3}, false},
		{"总量超过 Redis 范围", 5, PoolConfig{Reserved: 1, MaxSize: 3}, true},
		{"保底之和超过总量", 3, PoolConfig{Reserved: 2, MaxSize: 2}, true},
		{"预热超过保底", 3, PoolConfig{Reserved: 1, MinIdle: 2, MaxSize: 3}, true},
		{"保底超过上限", 3, PoolConfig{Reserved: 2, MaxSize: 1}, true},
		{"共享模式不能指定独立编号", 3, PoolConfig{MaxSize: 2, RedisDBBase: 1}, true},
		{"独立模式不能预留共享容量", 0, PoolConfig{Reserved: 1, MaxSize: 2}, true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			cfg := Config{PoolCapacity: tt.capacity, MaxRedisDB: 4, Pools: []PoolConfig{tt.pool, tt.pool}}
			err := cfg.validatePools()
			assert.Equal(t, tt.wantErr, err != nil)
		})
	}
}
