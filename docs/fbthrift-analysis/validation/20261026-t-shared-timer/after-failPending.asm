0000000000000000 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()>:
   0:	55                   	push   %rbp
   1:	48 89 e5             	mov    %rsp,%rbp
   4:	41 57                	push   %r15
   6:	41 56                	push   %r14
   8:	41 55                	push   %r13
   a:	41 54                	push   %r12
   c:	53                   	push   %rbx
   d:	48 83 ec 18          	sub    $0x18,%rsp
  11:	48 8b 9f d8 00 00 00 	mov    0xd8(%rdi),%rbx
  18:	48 85 db             	test   %rbx,%rbx
  1b:	0f 84 d1 01 00 00    	je     1f2 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1f2>
  21:	49 89 fe             	mov    %rdi,%r14
  24:	8b 43 08             	mov    0x8(%rbx),%eax
  27:	66 0f 1f 84 00 00 00 	nopw   0x0(%rax,%rax,1)
  2e:	00 00
  30:	85 c0                	test   %eax,%eax
  32:	0f 84 ba 01 00 00    	je     1f2 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1f2>
  38:	8d 48 01             	lea    0x1(%rax),%ecx
  3b:	f0 0f b1 4b 08       	lock cmpxchg %ecx,0x8(%rbx)
  40:	75 ee                	jne    30 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x30>
  42:	48 b9 01 00 00 00 01 	movabs $0x100000001,%rcx
  49:	00 00 00
  4c:	41 c6 86 3d 01 00 00 	movb   $0x1,0x13d(%r14)
  53:	01
  54:	0f 57 c0             	xorps  %xmm0,%xmm0
  57:	4d 8b be c8 00 00 00 	mov    0xc8(%r14),%r15
  5e:	41 0f 11 86 c0 00 00 	movups %xmm0,0xc0(%r14)
  65:	00
  66:	4d 85 ff             	test   %r15,%r15
  69:	74 45                	je     b0 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xb0>
  6b:	49 8b 47 08          	mov    0x8(%r15),%rax
  6f:	48 39 c8             	cmp    %rcx,%rax
  72:	75 1c                	jne    90 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x90>
  74:	49 c7 47 08 00 00 00 	movq   $0x0,0x8(%r15)
  7b:	00
  7c:	49 8b 07             	mov    (%r15),%rax
  7f:	4c 89 ff             	mov    %r15,%rdi
  82:	ff 50 10             	call   *0x10(%rax)
  85:	49 8b 07             	mov    (%r15),%rax
  88:	4c 89 ff             	mov    %r15,%rdi
  8b:	ff 50 18             	call   *0x18(%rax)
  8e:	eb 20                	jmp    b0 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xb0>
  90:	48 8b 0d 00 00 00 00 	mov    0x0(%rip),%rcx        # 97 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x97>
			93: R_X86_64_REX_GOTPCRELX	__libc_single_threaded-0x4
  97:	80 39 00             	cmpb   $0x0,(%rcx)
  9a:	0f 84 31 01 00 00    	je     1d1 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1d1>
  a0:	8d 48 ff             	lea    -0x1(%rax),%ecx
  a3:	41 89 4f 08          	mov    %ecx,0x8(%r15)
  a7:	83 f8 01             	cmp    $0x1,%eax
  aa:	0f 84 35 01 00 00    	je     1e5 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1e5>
  b0:	49 8b 86 b0 00 00 00 	mov    0xb0(%r14),%rax
  b7:	48 85 c0             	test   %rax,%rax
  ba:	74 1b                	je     d7 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xd7>
  bc:	49 8d 8e b0 00 00 00 	lea    0xb0(%r14),%rcx
  c3:	49 8b 96 b8 00 00 00 	mov    0xb8(%r14),%rdx
  ca:	48 89 02             	mov    %rax,(%rdx)
  cd:	48 89 50 08          	mov    %rdx,0x8(%rax)
  d1:	0f 57 c0             	xorps  %xmm0,%xmm0
  d4:	0f 11 01             	movups %xmm0,(%rcx)
  d7:	41 c7 86 38 01 00 00 	movl   $0x0,0x138(%r14)
  de:	00 00 00 00
  e2:	4c 89 f7             	mov    %r14,%rdi
  e5:	e8 00 00 00 00       	call   ea <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xea>
			e6: R_X86_64_PLT32	folly::EventHandler::unregisterHandler()-0x4
  ea:	49 83 be f0 00 00 00 	cmpq   $0x0,0xf0(%r14)
  f1:	00
  f2:	74 6f                	je     163 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x163>
  f4:	4d 8d be f0 00 00 00 	lea    0xf0(%r14),%r15
  fb:	4c 8d 6d d0          	lea    -0x30(%rbp),%r13
  ff:	eb 15                	jmp    116 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x116>
 101:	66 66 66 66 66 66 2e 	data16 data16 data16 data16 data16 cs nopw 0x0(%rax,%rax,1)
 108:	0f 1f 84 00 00 00 00
 10f:	00
 110:	49 83 3f 00          	cmpq   $0x0,(%r15)
 114:	74 4d                	je     163 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x163>
 116:	49 8b 86 00 01 00 00 	mov    0x100(%r14),%rax
 11d:	4c 8b 60 f0          	mov    -0x10(%rax),%r12
 121:	48 89 45 d0          	mov    %rax,-0x30(%rbp)
 125:	48 8d 7d c8          	lea    -0x38(%rbp),%rdi
 129:	4c 89 fe             	mov    %r15,%rsi
 12c:	4c 89 ea             	mov    %r13,%rdx
 12f:	e8 00 00 00 00       	call   134 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x134>
			130: R_X86_64_PLT32	boost::intrusive::bstree_impl<boost::intrusive::mhtraits<apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode, boost::intrusive::set_member_hook<>, &apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode::pendingHook>, void, apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::Earlier, unsigned long, true, (boost::intrusive::algo_types)5, void>::erase(boost::intrusive::tree_iterator<boost::intrusive::mhtraits<apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode, boost::intrusive::set_member_hook<>, &apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode::pendingHook>, true>)-0x4
 134:	4d 85 e4             	test   %r12,%r12
 137:	74 05                	je     13e <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x13e>
 139:	41 ff 44 24 08       	incl   0x8(%r12)
 13e:	4c 89 e7             	mov    %r12,%rdi
 141:	be 04 00 00 00       	mov    $0x4,%esi
 146:	e8 00 00 00 00       	call   14b <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x14b>
			147: R_X86_64_PLT32	apache::thrift::urmalab::UrmaAsyncTransport::readError(apache::thrift::urmalab::Status)-0x4
 14b:	41 ff 4c 24 08       	decl   0x8(%r12)
 150:	75 be                	jne    110 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x110>
 152:	49 8b 04 24          	mov    (%r12),%rax
 156:	4c 89 e7             	mov    %r12,%rdi
 159:	be 01 00 00 00       	mov    $0x1,%esi
 15e:	ff 50 10             	call   *0x10(%rax)
 161:	eb ad                	jmp    110 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x110>
 163:	48 8b 43 08          	mov    0x8(%rbx),%rax
 167:	48 b9 01 00 00 00 01 	movabs $0x100000001,%rcx
 16e:	00 00 00
 171:	48 39 c8             	cmp    %rcx,%rax
 174:	75 1c                	jne    192 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x192>
 176:	48 c7 43 08 00 00 00 	movq   $0x0,0x8(%rbx)
 17d:	00
 17e:	48 8b 03             	mov    (%rbx),%rax
 181:	48 89 df             	mov    %rbx,%rdi
 184:	ff 50 10             	call   *0x10(%rax)
 187:	48 8b 03             	mov    (%rbx),%rax
 18a:	48 89 df             	mov    %rbx,%rdi
 18d:	ff 50 18             	call   *0x18(%rax)
 190:	eb 17                	jmp    1a9 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1a9>
 192:	48 8b 0d 00 00 00 00 	mov    0x0(%rip),%rcx        # 199 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x199>
			195: R_X86_64_REX_GOTPCRELX	__libc_single_threaded-0x4
 199:	80 39 00             	cmpb   $0x0,(%rcx)
 19c:	74 1a                	je     1b8 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1b8>
 19e:	8d 48 ff             	lea    -0x1(%rax),%ecx
 1a1:	89 4b 08             	mov    %ecx,0x8(%rbx)
 1a4:	83 f8 01             	cmp    $0x1,%eax
 1a7:	74 1e                	je     1c7 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1c7>
 1a9:	48 83 c4 18          	add    $0x18,%rsp
 1ad:	5b                   	pop    %rbx
 1ae:	41 5c                	pop    %r12
 1b0:	41 5d                	pop    %r13
 1b2:	41 5e                	pop    %r14
 1b4:	41 5f                	pop    %r15
 1b6:	5d                   	pop    %rbp
 1b7:	c3                   	ret
 1b8:	b8 ff ff ff ff       	mov    $0xffffffff,%eax
 1bd:	f0 0f c1 43 08       	lock xadd %eax,0x8(%rbx)
 1c2:	83 f8 01             	cmp    $0x1,%eax
 1c5:	75 e2                	jne    1a9 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1a9>
 1c7:	48 89 df             	mov    %rbx,%rdi
 1ca:	e8 00 00 00 00       	call   1cf <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1cf>
			1cb: R_X86_64_PLT32	std::_Sp_counted_base<(__gnu_cxx::_Lock_policy)2>::_M_release_last_use_cold()-0x4
 1cf:	eb d8                	jmp    1a9 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1a9>
 1d1:	b8 ff ff ff ff       	mov    $0xffffffff,%eax
 1d6:	f0 41 0f c1 47 08    	lock xadd %eax,0x8(%r15)
 1dc:	83 f8 01             	cmp    $0x1,%eax
 1df:	0f 85 cb fe ff ff    	jne    b0 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xb0>
 1e5:	4c 89 ff             	mov    %r15,%rdi
 1e8:	e8 00 00 00 00       	call   1ed <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1ed>
			1e9: R_X86_64_PLT32	std::_Sp_counted_base<(__gnu_cxx::_Lock_policy)2>::_M_release_last_use_cold()-0x4
 1ed:	e9 be fe ff ff       	jmp    b0 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0xb0>
 1f2:	bf 08 00 00 00       	mov    $0x8,%edi
 1f7:	e8 00 00 00 00       	call   1fc <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x1fc>
			1f8: R_X86_64_PLT32	__cxa_allocate_exception-0x4
 1fc:	48 8b 0d 00 00 00 00 	mov    0x0(%rip),%rcx        # 203 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x203>
			1ff: R_X86_64_REX_GOTPCRELX	vtable for std::bad_weak_ptr-0x4
 203:	48 83 c1 10          	add    $0x10,%rcx
 207:	48 89 08             	mov    %rcx,(%rax)
 20a:	48 8b 35 00 00 00 00 	mov    0x0(%rip),%rsi        # 211 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x211>
			20d: R_X86_64_REX_GOTPCRELX	typeinfo for std::bad_weak_ptr-0x4
 211:	48 8b 15 00 00 00 00 	mov    0x0(%rip),%rdx        # 218 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x218>
			214: R_X86_64_REX_GOTPCRELX	std::bad_weak_ptr::~bad_weak_ptr()-0x4
 218:	48 89 c7             	mov    %rax,%rdi
 21b:	e8 00 00 00 00       	call   220 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x220>
			21c: R_X86_64_PLT32	__cxa_throw-0x4
 220:	48 89 c7             	mov    %rax,%rdi
 223:	e8 00 00 00 00       	call   228 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()+0x228>
			224: R_X86_64_PLT32	__clang_call_terminate-0x4
 228:	48 89 c7             	mov    %rax,%rdi
 22b:	e8 00 00 00 00       	call   230 <.L.str.19+0xa>
			22c: R_X86_64_PLT32	__clang_call_terminate-0x4
