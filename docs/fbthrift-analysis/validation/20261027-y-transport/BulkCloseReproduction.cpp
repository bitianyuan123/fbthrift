#include "Core.h"
#include "FakeProvider.h"
#include <cstdio>
using namespace apache::thrift::urmalab;
using namespace apache::thrift::urmalab::test;
int main() {
  for (auto mode : {TransferMode::WriteImm, TransferMode::Read}) {
    Config c{4,4,64,8}; c.transferMode=mode;
    auto lp=std::make_unique<FakeProvider>(), rp=std::make_unique<FakeProvider>();
    auto* l=lp.get(); auto* r=rp.get(); l->pair(r);r->pair(l);
    Core left(c,std::move(lp)), right(c,std::move(rp));
    if (!left.connect(right.endpoint()) || !right.connect(left.endpoint())) return 2;
    l->reverseCq=true;
    left.drain();right.drain();
    for(unsigned n=0;n<3;++n){left.progress();right.progress();}
    std::printf("mode=%u left=%u right=%u leftErrors=%llu rightErrors=%llu\n",unsigned(mode),unsigned(left.state()),unsigned(right.state()),(unsigned long long)left.counters().protocolErrors,(unsigned long long)right.counters().protocolErrors);
  }
}
