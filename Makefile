# 套管冲洗偏心环空试算 —— C++ 求解器构建目标
CXX      ?= g++
CXXSTD   ?= c++17
WARN     := -Wall -Wextra -Wpedantic
OPT      := -O2
BUILD    := build
SOLVER   := $(BUILD)/solver
ASAN     := $(BUILD)/solver-asan
SRC      := solver/main.cpp

.PHONY: all clean test asan verify web

all: $(SOLVER)

$(BUILD):
	mkdir -p $(BUILD)

$(SOLVER): $(SRC) | $(BUILD)
	$(CXX) -std=$(CXXSTD) $(OPT) $(WARN) $(SRC) -o $@

# ASan + UBSan 自测构建（不用于 RSS 测量；RSS 限制针对非 ASan 进程）
$(ASAN): $(SRC) | $(BUILD)
	$(CXX) -std=$(CXXSTD) -O1 -g $(WARN) \
		-fsanitize=address,undefined -fno-omit-frame-pointer \
		$(SRC) -o $@

# 内置数值自测（解析解对照 / 收敛 / 镜像 / 确定性）
test: $(SOLVER)
	$(SOLVER) --selftest

# ASan + UBSan 自测：统一走 tests/asan_selftest.sh
# （构建 solver-asan + 全量 --selftest + 三个关键工况；脚本含环境信号抖动重试）
asan:
	bash tests/asan_selftest.sh

# 端到端核验：9 次交替重复、解析误差、镜像、RSS、（可选）HTTP
verify: $(SOLVER)
	python3 tests/verify.py --solver $(SOLVER)

# 本地启动 Flask 页面（系统 python 若无 flask，请用 PYTHONPATH 指向安装目录）
web: $(SOLVER)
	python3 app/app.py

clean:
	rm -rf $(BUILD)
