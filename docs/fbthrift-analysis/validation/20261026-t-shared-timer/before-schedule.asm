0000000000000000 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)>:
   0:	55                   	push   %rbp
   1:	48 89 e5             	mov    %rsp,%rbp
   4:	41 57                	push   %r15
   6:	41 56                	push   %r14
   8:	41 54                	push   %r12
   a:	53                   	push   %rbx
   b:	48 83 ec 20          	sub    $0x20,%rsp
   f:	48 8b 9f d8 00 00 00 	mov    0xd8(%rdi),%rbx
  16:	48 85 db             	test   %rbx,%rbx
  19:	0f 84 4c 02 00 00    	je     26b <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x26b>
  1f:	49 89 d4             	mov    %rdx,%r12
  22:	49 89 f7             	mov    %rsi,%r15
  25:	49 89 fe             	mov    %rdi,%r14
  28:	8b 43 08             	mov    0x8(%rbx),%eax
  2b:	0f 1f 44 00 00       	nopl   0x0(%rax,%rax,1)
  30:	85 c0                	test   %eax,%eax
  32:	0f 84 33 02 00 00    	je     26b <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x26b>
  38:	8d 48 01             	lea    0x1(%rax),%ecx
  3b:	f0 0f b1 4b 08       	lock cmpxchg %ecx,0x8(%rbx)
  40:	75 ee                	jne    30 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x30>
  42:	4c 89 f7             	mov    %r14,%rdi
  45:	4c 89 fe             	mov    %r15,%rsi
  48:	e8 00 00 00 00       	call   4d <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x4d>
			49: R_X86_64_PLT32	apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::cancel(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&)-0x4
  4d:	4d 89 67 08          	mov    %r12,0x8(%r15)
  51:	49 8d be f8 00 00 00 	lea    0xf8(%r14),%rdi
  58:	49 8b b6 f8 00 00 00 	mov    0xf8(%r14),%rsi
  5f:	48 85 f6             	test   %rsi,%rsi
  62:	0f 84 87 00 00 00    	je     ef <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xef>
  68:	31 d2                	xor    %edx,%edx
  6a:	eb 0d                	jmp    79 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x79>
  6c:	0f 1f 40 00          	nopl   0x0(%rax)
  70:	48 8b 34 30          	mov    (%rax,%rsi,1),%rsi
  74:	48 85 f6             	test   %rsi,%rsi
  77:	74 36                	je     af <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xaf>
  79:	48 89 f0             	mov    %rsi,%rax
  7c:	4c 8b 46 f8          	mov    -0x8(%rsi),%r8
  80:	b1 01                	mov    $0x1,%cl
  82:	be 08 00 00 00       	mov    $0x8,%esi
  87:	4d 39 e0             	cmp    %r12,%r8
  8a:	77 e4                	ja     70 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x70>
  8c:	4c 8d 48 f0          	lea    -0x10(%rax),%r9
  90:	4d 39 e0             	cmp    %r12,%r8
  93:	41 0f 94 c0          	sete   %r8b
  97:	4d 39 f9             	cmp    %r15,%r9
  9a:	41 0f 97 c1          	seta   %r9b
  9e:	45 84 c1             	test   %r8b,%r9b
  a1:	75 cd                	jne    70 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x70>
  a3:	be 10 00 00 00       	mov    $0x10,%esi
  a8:	31 c9                	xor    %ecx,%ecx
  aa:	48 89 c2             	mov    %rax,%rdx
  ad:	eb c1                	jmp    70 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x70>
  af:	48 85 d2             	test   %rdx,%rdx
  b2:	74 1f                	je     d3 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xd3>
  b4:	48 8b 72 f8          	mov    -0x8(%rdx),%rsi
  b8:	4c 39 e6             	cmp    %r12,%rsi
  bb:	72 16                	jb     d3 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xd3>
  bd:	48 83 c2 f0          	add    $0xfffffffffffffff0,%rdx
  c1:	4c 39 e6             	cmp    %r12,%rsi
  c4:	40 0f 95 c6          	setne  %sil
  c8:	4c 39 fa             	cmp    %r15,%rdx
  cb:	0f 93 c2             	setae  %dl
  ce:	40 08 f2             	or     %sil,%dl
  d1:	75 70                	jne    143 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x143>
  d3:	49 8d 77 10          	lea    0x10(%r15),%rsi
  d7:	84 c9                	test   %cl,%cl
  d9:	74 1d                	je     f8 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xf8>
  db:	48 39 f8             	cmp    %rdi,%rax
  de:	74 33                	je     113 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x113>
  e0:	48 89 70 08          	mov    %rsi,0x8(%rax)
  e4:	49 3b 86 00 01 00 00 	cmp    0x100(%r14),%rax
  eb:	75 3e                	jne    12b <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x12b>
  ed:	eb 32                	jmp    121 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x121>
  ef:	49 8d 77 10          	lea    0x10(%r15),%rsi
  f3:	48 89 f8             	mov    %rdi,%rax
  f6:	eb 1b                	jmp    113 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x113>
  f8:	48 39 f8             	cmp    %rdi,%rax
  fb:	74 16                	je     113 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x113>
  fd:	48 89 70 10          	mov    %rsi,0x10(%rax)
 101:	49 3b 86 08 01 00 00 	cmp    0x108(%r14),%rax
 108:	75 21                	jne    12b <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x12b>
 10a:	49 8d 8e 08 01 00 00 	lea    0x108(%r14),%rcx
 111:	eb 15                	jmp    128 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x128>
 113:	49 89 b6 f8 00 00 00 	mov    %rsi,0xf8(%r14)
 11a:	49 89 b6 08 01 00 00 	mov    %rsi,0x108(%r14)
 121:	49 8d 8e 00 01 00 00 	lea    0x100(%r14),%rcx
 128:	48 89 31             	mov    %rsi,(%rcx)
 12b:	49 89 47 10          	mov    %rax,0x10(%r15)
 12f:	0f 57 c0             	xorps  %xmm0,%xmm0
 132:	41 0f 11 47 18       	movups %xmm0,0x18(%r15)
 137:	e8 00 00 00 00       	call   13c <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x13c>
			138: R_X86_64_PLT32	boost::intrusive::rbtree_algorithms<boost::intrusive::rbtree_node_traits<void*, false> >::rebalance_after_insertion(boost::intrusive::rbtree_node<void*>*, boost::intrusive::rbtree_node<void*>*)-0x4
 13c:	49 ff 86 f0 00 00 00 	incq   0xf0(%r14)
 143:	41 80 be 3d 01 00 00 	cmpb   $0x1,0x13d(%r14)
 14a:	01
 14b:	75 3e                	jne    18b <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x18b>
 14d:	4c 89 f7             	mov    %r14,%rdi
 150:	e8 00 00 00 00       	call   155 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x155>
			151: R_X86_64_PLT32	apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()-0x4
 155:	48 8b 43 08          	mov    0x8(%rbx),%rax
 159:	48 b9 01 00 00 00 01 	movabs $0x100000001,%rcx
 160:	00 00 00
 163:	48 39 c8             	cmp    %rcx,%rax
 166:	0f 85 c2 00 00 00    	jne    22e <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x22e>
 16c:	48 c7 43 08 00 00 00 	movq   $0x0,0x8(%rbx)
 173:	00
 174:	48 8b 03             	mov    (%rbx),%rax
 177:	48 89 df             	mov    %rbx,%rdi
 17a:	ff 50 10             	call   *0x10(%rax)
 17d:	48 8b 03             	mov    (%rbx),%rax
 180:	48 89 df             	mov    %rbx,%rdi
 183:	ff 50 18             	call   *0x18(%rax)
 186:	e9 ba 00 00 00       	jmp    245 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x245>
 18b:	41 80 be 3c 01 00 00 	cmpb   $0x0,0x13c(%r14)
 192:	00
 193:	75 c0                	jne    155 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x155>
 195:	49 83 be f0 00 00 00 	cmpq   $0x0,0xf0(%r14)
 19c:	00
 19d:	74 b6                	je     155 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x155>
 19f:	41 83 be 38 01 00 00 	cmpl   $0x0,0x138(%r14)
 1a6:	00
 1a7:	75 ac                	jne    155 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x155>
 1a9:	4d 8b be 00 01 00 00 	mov    0x100(%r14),%r15
 1b0:	49 8b 86 30 01 00 00 	mov    0x130(%r14),%rax
 1b7:	49 8b 4f f8          	mov    -0x8(%r15),%rcx
 1bb:	48 ff c8             	dec    %rax
 1be:	48 39 c8             	cmp    %rcx,%rax
 1c1:	72 92                	jb     155 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x155>
 1c3:	0f 57 c0             	xorps  %xmm0,%xmm0
 1c6:	48 89 c8             	mov    %rcx,%rax
 1c9:	48 c1 e8 09          	shr    $0x9,%rax
 1cd:	48 ba 53 5a 9b a0 2f 	movabs $0x44b82fa09b5a53,%rdx
 1d4:	b8 44 00
 1d7:	48 f7 e2             	mul    %rdx
 1da:	0f 29 45 c0          	movaps %xmm0,-0x40(%rbp)
 1de:	48 c1 ea 0b          	shr    $0xb,%rdx
 1e2:	48 89 55 d0          	mov    %rdx,-0x30(%rbp)
 1e6:	48 69 c2 00 ca 9a 3b 	imul   $0x3b9aca00,%rdx,%rax
 1ed:	48 29 c1             	sub    %rax,%rcx
 1f0:	48 89 4d d8          	mov    %rcx,-0x28(%rbp)
 1f4:	49 8b 47 f0          	mov    -0x10(%r15),%rax
 1f8:	48 ff 80 50 06 00 00 	incq   0x650(%rax)
 1ff:	41 8b be e0 00 00 00 	mov    0xe0(%r14),%edi
 206:	48 8d 55 c0          	lea    -0x40(%rbp),%rdx
 20a:	be 01 00 00 00       	mov    $0x1,%esi
 20f:	31 c9                	xor    %ecx,%ecx
 211:	e8 00 00 00 00       	call   216 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x216>
			212: R_X86_64_PLT32	timerfd_settime-0x4
 216:	85 c0                	test   %eax,%eax
 218:	0f 85 2f ff ff ff    	jne    14d <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x14d>
 21e:	49 8b 47 f8          	mov    -0x8(%r15),%rax
 222:	49 89 86 30 01 00 00 	mov    %rax,0x130(%r14)
 229:	e9 27 ff ff ff       	jmp    155 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x155>
 22e:	48 8b 0d 00 00 00 00 	mov    0x0(%rip),%rcx        # 235 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x235>
			231: R_X86_64_REX_GOTPCRELX	__libc_single_threaded-0x4
 235:	80 39 00             	cmpb   $0x0,(%rcx)
 238:	74 18                	je     252 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x252>
 23a:	8d 48 ff             	lea    -0x1(%rax),%ecx
 23d:	89 4b 08             	mov    %ecx,0x8(%rbx)
 240:	83 f8 01             	cmp    $0x1,%eax
 243:	74 1c                	je     261 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x261>
 245:	48 83 c4 20          	add    $0x20,%rsp
 249:	5b                   	pop    %rbx
 24a:	41 5c                	pop    %r12
 24c:	41 5e                	pop    %r14
 24e:	41 5f                	pop    %r15
 250:	5d                   	pop    %rbp
 251:	c3                   	ret
 252:	b8 ff ff ff ff       	mov    $0xffffffff,%eax
 257:	f0 0f c1 43 08       	lock xadd %eax,0x8(%rbx)
 25c:	83 f8 01             	cmp    $0x1,%eax
 25f:	75 e4                	jne    245 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x245>
 261:	48 89 df             	mov    %rbx,%rdi
 264:	e8 00 00 00 00       	call   269 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x269>
			265: R_X86_64_PLT32	std::_Sp_counted_base<(__gnu_cxx::_Lock_policy)2>::_M_release_last_use_cold()-0x4
 269:	eb da                	jmp    245 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x245>
 26b:	bf 08 00 00 00       	mov    $0x8,%edi
 270:	e8 00 00 00 00       	call   275 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x275>
			271: R_X86_64_PLT32	__cxa_allocate_exception-0x4
 275:	48 8b 0d 00 00 00 00 	mov    0x0(%rip),%rcx        # 27c <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x27c>
			278: R_X86_64_REX_GOTPCRELX	vtable for std::bad_weak_ptr-0x4
 27c:	48 83 c1 10          	add    $0x10,%rcx
 280:	48 89 08             	mov    %rcx,(%rax)
 283:	48 8b 35 00 00 00 00 	mov    0x0(%rip),%rsi        # 28a <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x28a>
			286: R_X86_64_REX_GOTPCRELX	typeinfo for std::bad_weak_ptr-0x4
 28a:	48 8b 15 00 00 00 00 	mov    0x0(%rip),%rdx        # 291 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x291>
			28d: R_X86_64_REX_GOTPCRELX	std::bad_weak_ptr::~bad_weak_ptr()-0x4
 291:	48 89 c7             	mov    %rax,%rdi
 294:	e8 00 00 00 00       	call   299 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x299>
			295: R_X86_64_PLT32	__cxa_throw-0x4
 299:	48 89 c7             	mov    %rax,%rdi
 29c:	e8 00 00 00 00       	call   2a1 <GCC_except_table57+0x9>
			29d: R_X86_64_PLT32	__clang_call_terminate-0x4
