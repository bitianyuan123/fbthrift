0000000000000000 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()>:
   0:	55                   	push   %rbp
   1:	48 89 e5             	mov    %rsp,%rbp
   4:	41 57                	push   %r15
   6:	41 56                	push   %r14
   8:	41 55                	push   %r13
   a:	41 54                	push   %r12
   c:	53                   	push   %rbx
   d:	48 83 ec 18          	sub    $0x18,%rsp
  11:	48 89 fb             	mov    %rdi,%rbx
  14:	c6 87 3d 01 00 00 01 	movb   $0x1,0x13d(%rdi)
  1b:	0f 57 c0             	xorps  %xmm0,%xmm0
  1e:	4c 8b b7 c8 00 00 00 	mov    0xc8(%rdi),%r14
  25:	0f 11 87 c0 00 00 00 	movups %xmm0,0xc0(%rdi)
  2c:	4d 85 f6             	test   %r14,%r14
  2f:	74 4f                	je     80 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x80>
  31:	49 8b 46 08          	mov    0x8(%r14),%rax
  35:	48 b9 01 00 00 00 01 	movabs $0x100000001,%rcx
  3c:	00 00 00
  3f:	48 39 c8             	cmp    %rcx,%rax
  42:	75 1c                	jne    60 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x60>
  44:	49 c7 46 08 00 00 00 	movq   $0x0,0x8(%r14)
  4b:	00
  4c:	49 8b 06             	mov    (%r14),%rax
  4f:	4c 89 f7             	mov    %r14,%rdi
  52:	ff 50 10             	call   *0x10(%rax)
  55:	49 8b 06             	mov    (%r14),%rax
  58:	4c 89 f7             	mov    %r14,%rdi
  5b:	ff 50 18             	call   *0x18(%rax)
  5e:	eb 20                	jmp    80 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x80>
  60:	48 8b 0d 00 00 00 00 	mov    0x0(%rip),%rcx        # 67 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x67>
			63: R_X86_64_REX_GOTPCRELX	__libc_single_threaded-0x4
  67:	80 39 00             	cmpb   $0x0,(%rcx)
  6a:	0f 84 cf 00 00 00    	je     13f <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x13f>
  70:	8d 48 ff             	lea    -0x1(%rax),%ecx
  73:	41 89 4e 08          	mov    %ecx,0x8(%r14)
  77:	83 f8 01             	cmp    $0x1,%eax
  7a:	0f 84 d3 00 00 00    	je     153 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x153>
  80:	48 8b 83 b0 00 00 00 	mov    0xb0(%rbx),%rax
  87:	48 85 c0             	test   %rax,%rax
  8a:	74 1b                	je     a7 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xa7>
  8c:	48 8d 8b b0 00 00 00 	lea    0xb0(%rbx),%rcx
  93:	48 8b 93 b8 00 00 00 	mov    0xb8(%rbx),%rdx
  9a:	48 89 02             	mov    %rax,(%rdx)
  9d:	48 89 50 08          	mov    %rdx,0x8(%rax)
  a1:	0f 57 c0             	xorps  %xmm0,%xmm0
  a4:	0f 11 01             	movups %xmm0,(%rcx)
  a7:	c7 83 38 01 00 00 00 	movl   $0x0,0x138(%rbx)
  ae:	00 00 00
  b1:	48 89 df             	mov    %rbx,%rdi
  b4:	e8 00 00 00 00       	call   b9 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xb9>
			b5: R_X86_64_PLT32	folly::EventHandler::unregisterHandler()-0x4
  b9:	48 83 bb f0 00 00 00 	cmpq   $0x0,0xf0(%rbx)
  c0:	00
  c1:	74 6d                	je     130 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x130>
  c3:	4c 8d b3 f0 00 00 00 	lea    0xf0(%rbx),%r14
  ca:	4c 8d 7d c8          	lea    -0x38(%rbp),%r15
  ce:	4c 8d 65 d0          	lea    -0x30(%rbp),%r12
  d2:	eb 12                	jmp    e6 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xe6>
  d4:	66 66 66 2e 0f 1f 84 	data16 data16 cs nopw 0x0(%rax,%rax,1)
  db:	00 00 00 00 00
  e0:	49 83 3e 00          	cmpq   $0x0,(%r14)
  e4:	74 4a                	je     130 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x130>
  e6:	48 8b 83 00 01 00 00 	mov    0x100(%rbx),%rax
  ed:	4c 8b 68 f0          	mov    -0x10(%rax),%r13
  f1:	48 89 45 d0          	mov    %rax,-0x30(%rbp)
  f5:	4c 89 ff             	mov    %r15,%rdi
  f8:	4c 89 f6             	mov    %r14,%rsi
  fb:	4c 89 e2             	mov    %r12,%rdx
  fe:	e8 00 00 00 00       	call   103 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x103>
			ff: R_X86_64_PLT32	boost::intrusive::bstree_impl<boost::intrusive::mhtraits<apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode, boost::intrusive::set_member_hook<>, &apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode::pendingHook>, void, apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::Earlier, unsigned long, true, (boost::intrusive::algo_types)5, void>::erase(boost::intrusive::tree_iterator<boost::intrusive::mhtraits<apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode, boost::intrusive::set_member_hook<>, &apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode::pendingHook>, true>)-0x4
 103:	4d 85 ed             	test   %r13,%r13
 106:	74 04                	je     10c <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x10c>
 108:	41 ff 45 08          	incl   0x8(%r13)
 10c:	4c 89 ef             	mov    %r13,%rdi
 10f:	be 04 00 00 00       	mov    $0x4,%esi
 114:	e8 00 00 00 00       	call   119 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x119>
			115: R_X86_64_PLT32	apache::thrift::urmalab::UrmaAsyncTransport::readError(apache::thrift::urmalab::Status)-0x4
 119:	41 ff 4d 08          	decl   0x8(%r13)
 11d:	75 c1                	jne    e0 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xe0>
 11f:	49 8b 45 00          	mov    0x0(%r13),%rax
 123:	4c 89 ef             	mov    %r13,%rdi
 126:	be 01 00 00 00       	mov    $0x1,%esi
 12b:	ff 50 10             	call   *0x10(%rax)
 12e:	eb b0                	jmp    e0 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xe0>
 130:	48 83 c4 18          	add    $0x18,%rsp
 134:	5b                   	pop    %rbx
 135:	41 5c                	pop    %r12
 137:	41 5d                	pop    %r13
 139:	41 5e                	pop    %r14
 13b:	41 5f                	pop    %r15
 13d:	5d                   	pop    %rbp
 13e:	c3                   	ret
 13f:	b8 ff ff ff ff       	mov    $0xffffffff,%eax
 144:	f0 41 0f c1 46 08    	lock xadd %eax,0x8(%r14)
 14a:	83 f8 01             	cmp    $0x1,%eax
 14d:	0f 85 2d ff ff ff    	jne    80 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x80>
 153:	4c 89 f7             	mov    %r14,%rdi
 156:	e8 00 00 00 00       	call   15b <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x15b>
			157: R_X86_64_PLT32	std::_Sp_counted_base<(__gnu_cxx::_Lock_policy)2>::_M_release_last_use_cold()-0x4
 15b:	e9 20 ff ff ff       	jmp    80 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x80>
 160:	48 89 c7             	mov    %rax,%rdi
 163:	e8 00 00 00 00       	call   168 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x168>
			164: R_X86_64_PLT32	__clang_call_terminate-0x4
 168:	48 89 c7             	mov    %rax,%rdi
 16b:	e8 00 00 00 00       	call   170 <GCC_except_table15+0x4>
			16c: R_X86_64_PLT32	__clang_call_terminate-0x4
