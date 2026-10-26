0000000000000000 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)>:
   0:	55                   	push   %rbp
   1:	48 89 e5             	mov    %rsp,%rbp
   4:	41 57                	push   %r15
   6:	41 56                	push   %r14
   8:	53                   	push   %rbx
   9:	48 83 ec 28          	sub    $0x28,%rsp
   d:	49 89 d7             	mov    %rdx,%r15
  10:	49 89 f6             	mov    %rsi,%r14
  13:	48 89 fb             	mov    %rdi,%rbx
  16:	e8 00 00 00 00       	call   1b <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1b>
			17: R_X86_64_PLT32	apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::cancel(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&)-0x4
  1b:	4d 89 7e 08          	mov    %r15,0x8(%r14)
  1f:	48 8d bb f8 00 00 00 	lea    0xf8(%rbx),%rdi
  26:	48 8b b3 f8 00 00 00 	mov    0xf8(%rbx),%rsi
  2d:	48 85 f6             	test   %rsi,%rsi
  30:	0f 84 89 00 00 00    	je     bf <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xbf>
  36:	31 d2                	xor    %edx,%edx
  38:	eb 0f                	jmp    49 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x49>
  3a:	66 0f 1f 44 00 00    	nopw   0x0(%rax,%rax,1)
  40:	48 8b 34 30          	mov    (%rax,%rsi,1),%rsi
  44:	48 85 f6             	test   %rsi,%rsi
  47:	74 36                	je     7f <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x7f>
  49:	48 89 f0             	mov    %rsi,%rax
  4c:	4c 8b 46 f8          	mov    -0x8(%rsi),%r8
  50:	b1 01                	mov    $0x1,%cl
  52:	be 08 00 00 00       	mov    $0x8,%esi
  57:	4d 39 f8             	cmp    %r15,%r8
  5a:	77 e4                	ja     40 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x40>
  5c:	4c 8d 48 f0          	lea    -0x10(%rax),%r9
  60:	4d 39 f8             	cmp    %r15,%r8
  63:	41 0f 94 c0          	sete   %r8b
  67:	4d 39 f1             	cmp    %r14,%r9
  6a:	41 0f 97 c1          	seta   %r9b
  6e:	45 84 c1             	test   %r8b,%r9b
  71:	75 cd                	jne    40 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x40>
  73:	be 10 00 00 00       	mov    $0x10,%esi
  78:	31 c9                	xor    %ecx,%ecx
  7a:	48 89 c2             	mov    %rax,%rdx
  7d:	eb c1                	jmp    40 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x40>
  7f:	48 85 d2             	test   %rdx,%rdx
  82:	74 1f                	je     a3 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xa3>
  84:	48 8b 72 f8          	mov    -0x8(%rdx),%rsi
  88:	4c 39 fe             	cmp    %r15,%rsi
  8b:	72 16                	jb     a3 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xa3>
  8d:	48 83 c2 f0          	add    $0xfffffffffffffff0,%rdx
  91:	4c 39 fe             	cmp    %r15,%rsi
  94:	40 0f 95 c6          	setne  %sil
  98:	4c 39 f2             	cmp    %r14,%rdx
  9b:	0f 93 c2             	setae  %dl
  9e:	40 08 f2             	or     %sil,%dl
  a1:	75 70                	jne    113 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x113>
  a3:	49 8d 76 10          	lea    0x10(%r14),%rsi
  a7:	84 c9                	test   %cl,%cl
  a9:	74 1d                	je     c8 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xc8>
  ab:	48 39 f8             	cmp    %rdi,%rax
  ae:	74 33                	je     e3 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xe3>
  b0:	48 89 70 08          	mov    %rsi,0x8(%rax)
  b4:	48 3b 83 00 01 00 00 	cmp    0x100(%rbx),%rax
  bb:	75 3e                	jne    fb <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xfb>
  bd:	eb 32                	jmp    f1 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xf1>
  bf:	49 8d 76 10          	lea    0x10(%r14),%rsi
  c3:	48 89 f8             	mov    %rdi,%rax
  c6:	eb 1b                	jmp    e3 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xe3>
  c8:	48 39 f8             	cmp    %rdi,%rax
  cb:	74 16                	je     e3 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xe3>
  cd:	48 89 70 10          	mov    %rsi,0x10(%rax)
  d1:	48 3b 83 08 01 00 00 	cmp    0x108(%rbx),%rax
  d8:	75 21                	jne    fb <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xfb>
  da:	48 8d 8b 08 01 00 00 	lea    0x108(%rbx),%rcx
  e1:	eb 15                	jmp    f8 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0xf8>
  e3:	48 89 b3 f8 00 00 00 	mov    %rsi,0xf8(%rbx)
  ea:	48 89 b3 08 01 00 00 	mov    %rsi,0x108(%rbx)
  f1:	48 8d 8b 00 01 00 00 	lea    0x100(%rbx),%rcx
  f8:	48 89 31             	mov    %rsi,(%rcx)
  fb:	49 89 46 10          	mov    %rax,0x10(%r14)
  ff:	0f 57 c0             	xorps  %xmm0,%xmm0
 102:	41 0f 11 46 18       	movups %xmm0,0x18(%r14)
 107:	e8 00 00 00 00       	call   10c <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x10c>
			108: R_X86_64_PLT32	boost::intrusive::rbtree_algorithms<boost::intrusive::rbtree_node_traits<void*, false> >::rebalance_after_insertion(boost::intrusive::rbtree_node<void*>*, boost::intrusive::rbtree_node<void*>*)-0x4
 10c:	48 ff 83 f0 00 00 00 	incq   0xf0(%rbx)
 113:	80 bb 3d 01 00 00 01 	cmpb   $0x1,0x13d(%rbx)
 11a:	75 12                	jne    12e <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x12e>
 11c:	48 89 df             	mov    %rbx,%rdi
 11f:	48 83 c4 28          	add    $0x28,%rsp
 123:	5b                   	pop    %rbx
 124:	41 5e                	pop    %r14
 126:	41 5f                	pop    %r15
 128:	5d                   	pop    %rbp
 129:	e9 00 00 00 00       	jmp    12e <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x12e>
			12a: R_X86_64_PLT32	apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()-0x4
 12e:	80 bb 3c 01 00 00 00 	cmpb   $0x0,0x13c(%rbx)
 135:	0f 85 a0 00 00 00    	jne    1db <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1db>
 13b:	48 83 bb f0 00 00 00 	cmpq   $0x0,0xf0(%rbx)
 142:	00
 143:	0f 84 92 00 00 00    	je     1db <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1db>
 149:	83 bb 38 01 00 00 00 	cmpl   $0x0,0x138(%rbx)
 150:	0f 85 85 00 00 00    	jne    1db <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1db>
 156:	4c 8b b3 00 01 00 00 	mov    0x100(%rbx),%r14
 15d:	48 8b 83 30 01 00 00 	mov    0x130(%rbx),%rax
 164:	49 8b 4e f8          	mov    -0x8(%r14),%rcx
 168:	48 ff c8             	dec    %rax
 16b:	48 39 c8             	cmp    %rcx,%rax
 16e:	72 6b                	jb     1db <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1db>
 170:	0f 57 c0             	xorps  %xmm0,%xmm0
 173:	48 89 c8             	mov    %rcx,%rax
 176:	48 c1 e8 09          	shr    $0x9,%rax
 17a:	48 ba 53 5a 9b a0 2f 	movabs $0x44b82fa09b5a53,%rdx
 181:	b8 44 00
 184:	48 f7 e2             	mul    %rdx
 187:	0f 29 45 c0          	movaps %xmm0,-0x40(%rbp)
 18b:	48 c1 ea 0b          	shr    $0xb,%rdx
 18f:	48 89 55 d0          	mov    %rdx,-0x30(%rbp)
 193:	48 69 c2 00 ca 9a 3b 	imul   $0x3b9aca00,%rdx,%rax
 19a:	48 29 c1             	sub    %rax,%rcx
 19d:	48 89 4d d8          	mov    %rcx,-0x28(%rbp)
 1a1:	49 8b 46 f0          	mov    -0x10(%r14),%rax
 1a5:	48 ff 80 50 06 00 00 	incq   0x650(%rax)
 1ac:	8b bb e0 00 00 00    	mov    0xe0(%rbx),%edi
 1b2:	48 8d 55 c0          	lea    -0x40(%rbp),%rdx
 1b6:	be 01 00 00 00       	mov    $0x1,%esi
 1bb:	31 c9                	xor    %ecx,%ecx
 1bd:	e8 00 00 00 00       	call   1c2 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1c2>
			1be: R_X86_64_PLT32	timerfd_settime-0x4
 1c2:	85 c0                	test   %eax,%eax
 1c4:	74 0a                	je     1d0 <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1d0>
 1c6:	48 89 df             	mov    %rbx,%rdi
 1c9:	e8 00 00 00 00       	call   1ce <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1ce>
			1ca: R_X86_64_PLT32	apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::failPending()-0x4
 1ce:	eb 0b                	jmp    1db <apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimer::schedule(apache::thrift::urmalab::UrmaAsyncTransport::SharedPollTimerNode&, unsigned long)+0x1db>
 1d0:	49 8b 46 f8          	mov    -0x8(%r14),%rax
 1d4:	48 89 83 30 01 00 00 	mov    %rax,0x130(%rbx)
 1db:	48 83 c4 28          	add    $0x28,%rsp
 1df:	5b                   	pop    %rbx
 1e0:	41 5e                	pop    %r14
 1e2:	41 5f                	pop    %r15
 1e4:	5d                   	pop    %rbp
 1e5:	c3                   	ret
