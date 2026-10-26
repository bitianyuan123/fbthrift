#include "Core.h"
#include "tests/FakeProvider.h"
#include <chrono>
#include <iostream>
#include <time.h>
using namespace apache::thrift::urmalab;
using apache::thrift::urmalab::test::FakeProvider;
static uint64_t cpuNs() {
  timespec t{}; clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &t);
  return uint64_t(t.tv_sec) * 1000000000 + t.tv_nsec;
}
int main() {
  auto lp=std::make_unique<FakeProvider>(),rp=std::make_unique<FakeProvider>();
  auto *l=lp.get(),*r=rp.get(); l->pair(r); r->pair(l);
  Config cfg{64,128,8192,64}; cfg.sendGatherParts=8;
  Core left(cfg,std::move(lp)),right(cfg,std::move(rp));
  if(!left.connect(right.endpoint()) || !right.connect(left.endpoint()))return 2;
  constexpr size_t count=8000000;
  for (unsigned batch : {8,1}) {
    for(unsigned warm=0;warm<10000;++warm)left.progress(64);
    const auto begin=std::chrono::steady_clock::now(); const auto cpu=cpuNs();
    for(size_t i=0;i<count;i+=batch) {
      Core::ProgressBatch scope(left);
      for(unsigned j=0;j<batch;++j) if(left.progress(64)!=0)return 3;
    }
    const auto elapsedCpu=cpuNs()-cpu;
    const auto elapsed=std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-begin).count();
    std::cout<<"{\"batch\":"<<batch<<",\"polls\":"<<count<<",\"cpu_ns_per_poll\":"<<double(elapsedCpu)/count<<",\"wall_ns_per_poll\":"<<double(elapsed)/count<<"}\n";
  }
  left.close();right.close();return left.retire()&&right.retire()?0:4;
}
