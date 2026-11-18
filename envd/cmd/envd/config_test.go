package main

import (
	"testing"

	"github.com/stretchr/testify/assert"
)

func Test_checkRedisDBs(t *testing.T) {
	tests := []struct {
		name    string
		pools   []PoolConfig
		wantErr bool
	}{
		{name: "相邻不重叠", pools: []PoolConfig{{Name: "a", MaxSize: 8}, {Name: "b", MaxSize: 8, RedisDBBase: 8}}},
		{name: "正好到上限", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 52}}},
		{name: "超过上限", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 56}}, wantErr: true},
		{name: "区间重叠", pools: []PoolConfig{{Name: "a", MaxSize: 8, RedisDBBase: 40}, {Name: "b", MaxSize: 8, RedisDBBase: 45}}, wantErr: true},
		{name: "base 为负", pools: []PoolConfig{{Name: "a", MaxSize: 1, RedisDBBase: -1}}, wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			err := checkRedisDBs(tt.pools, 60)
			assert.Equal(t, tt.wantErr, err != nil)
		})
	}
}
