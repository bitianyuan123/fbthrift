0000000000005840 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)>:
    5840:	55                   	push   %rbp
    5841:	48 89 e5             	mov    %rsp,%rbp
    5844:	41 57                	push   %r15
    5846:	41 56                	push   %r14
    5848:	41 55                	push   %r13
    584a:	41 54                	push   %r12
    584c:	53                   	push   %rbx
    584d:	48 81 ec 98 42 00 00 	sub    $0x4298,%rsp
    5854:	b0 02                	mov    $0x2,%al
    5856:	80 bf 38 07 00 00 01 	cmpb   $0x1,0x738(%rdi)
    585d:	75 45                	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    585f:	48 8d 4a df          	lea    -0x21(%rdx),%rcx
    5863:	48 83 f9 e0          	cmp    $0xffffffffffffffe0,%rcx
    5867:	72 3b                	jb     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5869:	48 85 f6             	test   %rsi,%rsi
    586c:	74 36                	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    586e:	80 bf 39 07 00 00 00 	cmpb   $0x0,0x739(%rdi)
    5875:	75 2d                	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5877:	48 83 bf 88 00 00 00 	cmpq   $0x0,0x88(%rdi)
    587e:	00
    587f:	74 35                	je     58b6 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x76>
    5881:	48 8b 8f 98 00 00 00 	mov    0x98(%rdi),%rcx
    5888:	0f b6 49 0c          	movzbl 0xc(%rcx),%ecx
    588c:	f6 c1 01             	test   $0x1,%cl
    588f:	75 13                	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5891:	48 8b 8f 88 00 00 00 	mov    0x88(%rdi),%rcx
    5898:	0f b6 89 d0 09 00 00 	movzbl 0x9d0(%rcx),%ecx
    589f:	f6 c1 01             	test   $0x1,%cl
    58a2:	74 12                	je     58b6 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x76>
    58a4:	48 81 c4 98 42 00 00 	add    $0x4298,%rsp
    58ab:	5b                   	pop    %rbx
    58ac:	41 5c                	pop    %r12
    58ae:	41 5d                	pop    %r13
    58b0:	41 5e                	pop    %r14
    58b2:	41 5f                	pop    %r15
    58b4:	5d                   	pop    %rbp
    58b5:	c3                   	ret
    58b6:	4c 8b 8f c8 06 00 00 	mov    0x6c8(%rdi),%r9
    58bd:	0f b6 47 6d          	movzbl 0x6d(%rdi),%eax
    58c1:	88 45 d6             	mov    %al,-0x2a(%rbp)
    58c4:	0f b6 9f 10 01 00 00 	movzbl 0x110(%rdi),%ebx
    58cb:	31 c0                	xor    %eax,%eax
    58cd:	80 fb 02             	cmp    $0x2,%bl
    58d0:	0f 94 c0             	sete   %al
    58d3:	4c 8b 9f 28 07 00 00 	mov    0x728(%rdi),%r11
    58da:	48 8b 8f 30 07 00 00 	mov    0x730(%rdi),%rcx
    58e1:	48 89 8d 58 ff ff ff 	mov    %rcx,-0xa8(%rbp)
    58e8:	48 8b 8f d8 06 00 00 	mov    0x6d8(%rdi),%rcx
    58ef:	48 89 8d 50 ff ff ff 	mov    %rcx,-0xb0(%rbp)
    58f6:	48 8b 8f 60 07 00 00 	mov    0x760(%rdi),%rcx
    58fd:	48 89 4d a0          	mov    %rcx,-0x60(%rbp)
    5901:	48 8b 8f d0 06 00 00 	mov    0x6d0(%rdi),%rcx
    5908:	48 89 8d 68 ff ff ff 	mov    %rcx,-0x98(%rbp)
    590f:	c1 e0 03             	shl    $0x3,%eax
    5912:	89 45 bc             	mov    %eax,-0x44(%rbp)
    5915:	48 8b 87 f0 06 00 00 	mov    0x6f0(%rdi),%rax
    591c:	48 89 45 b0          	mov    %rax,-0x50(%rbp)
    5920:	48 8b 87 18 07 00 00 	mov    0x718(%rdi),%rax
    5927:	48 89 45 88          	mov    %rax,-0x78(%rbp)
    592b:	48 8b 87 00 07 00 00 	mov    0x700(%rdi),%rax
    5932:	48 89 45 90          	mov    %rax,-0x70(%rbp)
    5936:	48 8b 87 10 07 00 00 	mov    0x710(%rdi),%rax
    593d:	48 89 45 98          	mov    %rax,-0x68(%rbp)
    5941:	4c 8d 7e 38          	lea    0x38(%rsi),%r15
    5945:	0f 57 c0             	xorps  %xmm0,%xmm0
    5948:	45 31 d2             	xor    %r10d,%r10d
    594b:	45 31 f6             	xor    %r14d,%r14d
    594e:	48 89 95 70 ff ff ff 	mov    %rdx,-0x90(%rbp)
    5955:	48 89 b5 78 ff ff ff 	mov    %rsi,-0x88(%rbp)
    595c:	4c 89 4d 80          	mov    %r9,-0x80(%rbp)
    5960:	88 5d d5             	mov    %bl,-0x2b(%rbp)
    5963:	4d 89 f0             	mov    %r14,%r8
    5966:	49 c1 e0 08          	shl    $0x8,%r8
    596a:	4e 8b 6c 06 08       	mov    0x8(%rsi,%r8,1),%r13
    596f:	b0 02                	mov    $0x2,%al
    5971:	4d 85 ed             	test   %r13,%r13
    5974:	0f 84 2a ff ff ff    	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    597a:	49 83 fd 0d          	cmp    $0xd,%r13
    597e:	0f 87 20 ff ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5984:	41 0f b6 49 3d       	movzbl 0x3d(%r9),%ecx
    5989:	49 39 cd             	cmp    %rcx,%r13
    598c:	0f 87 12 ff ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5992:	4c 89 75 c0          	mov    %r14,-0x40(%rbp)
    5996:	49 01 f0             	add    %rsi,%r8
    5999:	80 fb 01             	cmp    $0x1,%bl
    599c:	0f 94 c1             	sete   %cl
    599f:	80 fb 02             	cmp    $0x2,%bl
    59a2:	0f 94 c3             	sete   %bl
    59a5:	41 0f b6 70 10       	movzbl 0x10(%r8),%esi
    59aa:	40 84 f6             	test   %sil,%sil
    59ad:	41 0f 95 c4          	setne  %r12b
    59b1:	4c 89 6d c8          	mov    %r13,-0x38(%rbp)
    59b5:	49 83 fd 03          	cmp    $0x3,%r13
    59b9:	41 0f 93 c5          	setae  %r13b
    59bd:	40 80 fe 02          	cmp    $0x2,%sil
    59c1:	0f 95 c2             	setne  %dl
    59c4:	40 88 75 d7          	mov    %sil,-0x29(%rbp)
    59c8:	40 80 fe 01          	cmp    $0x1,%sil
    59cc:	41 0f 95 c1          	setne  %r9b
    59d0:	45 84 e5             	test   %r12b,%r13b
    59d3:	0f 85 cb fe ff ff    	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    59d9:	08 da                	or     %bl,%dl
    59db:	0f 84 c3 fe ff ff    	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    59e1:	41 08 c9             	or     %cl,%r9b
    59e4:	0f 84 ba fe ff ff    	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    59ea:	4c 8b 6d c8          	mov    -0x38(%rbp),%r13
    59ee:	4b 8d 0c 2a          	lea    (%r10,%r13,1),%rcx
    59f2:	48 89 8d 60 ff ff ff 	mov    %rcx,-0xa0(%rbp)
    59f9:	49 c1 e2 05          	shl    $0x5,%r10
    59fd:	49 01 ea             	add    %rbp,%r10
    5a00:	49 81 c2 40 bd ff ff 	add    $0xffffffffffffbd40,%r10
    5a07:	48 8b 4d c0          	mov    -0x40(%rbp),%rcx
    5a0b:	48 8d 0c 89          	lea    (%rcx,%rcx,4),%rcx
    5a0f:	48 c1 e1 04          	shl    $0x4,%rcx
    5a13:	48 8d 14 29          	lea    (%rcx,%rbp,1),%rdx
    5a17:	48 81 c2 40 f5 ff ff 	add    $0xfffffffffffff540,%rdx
    5a1e:	48 89 55 a8          	mov    %rdx,-0x58(%rbp)
    5a22:	0f 29 84 0d 80 f5 ff 	movaps %xmm0,-0xa80(%rbp,%rcx,1)
    5a29:	ff
    5a2a:	0f 29 84 0d 70 f5 ff 	movaps %xmm0,-0xa90(%rbp,%rcx,1)
    5a31:	ff
    5a32:	0f 29 84 0d 60 f5 ff 	movaps %xmm0,-0xaa0(%rbp,%rcx,1)
    5a39:	ff
    5a3a:	0f 29 84 0d 50 f5 ff 	movaps %xmm0,-0xab0(%rbp,%rcx,1)
    5a41:	ff
    5a42:	0f 29 84 0d 40 f5 ff 	movaps %xmm0,-0xac0(%rbp,%rcx,1)
    5a49:	ff
    5a4a:	31 c9                	xor    %ecx,%ecx
    5a4c:	45 31 e4             	xor    %r12d,%r12d
    5a4f:	48 8b b5 58 ff ff ff 	mov    -0xa8(%rbp),%rsi
    5a56:	66 2e 0f 1f 84 00 00 	cs nopw 0x0(%rax,%rax,1)
    5a5d:	00 00 00
    5a60:	41 0f 29 44 4a 10    	movaps %xmm0,0x10(%r10,%rcx,2)
    5a66:	41 0f 29 04 4a       	movaps %xmm0,(%r10,%rcx,2)
    5a6b:	49 8b 5c 0f f8       	mov    -0x8(%r15,%rcx,1),%rbx
    5a70:	49 39 db             	cmp    %rbx,%r11
    5a73:	0f 87 2b fe ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5a79:	49 89 d9             	mov    %rbx,%r9
    5a7c:	4d 29 d9             	sub    %r11,%r9
    5a7f:	48 89 f2             	mov    %rsi,%rdx
    5a82:	4c 29 ca             	sub    %r9,%rdx
    5a85:	0f 82 19 fe ff ff    	jb     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5a8b:	4d 8b 34 0f          	mov    (%r15,%rcx,1),%r14
    5a8f:	4d 89 f1             	mov    %r14,%r9
    5a92:	49 c1 e9 20          	shr    $0x20,%r9
    5a96:	0f 85 08 fe ff ff    	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5a9c:	4c 39 f2             	cmp    %r14,%rdx
    5a9f:	0f 82 ff fd ff ff    	jb     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5aa5:	49 89 1c 4a          	mov    %rbx,(%r10,%rcx,2)
    5aa9:	45 89 74 4a 08       	mov    %r14d,0x8(%r10,%rcx,2)
    5aae:	48 8b 95 50 ff ff ff 	mov    -0xb0(%rbp),%rdx
    5ab5:	49 89 54 4a 10       	mov    %rdx,0x10(%r10,%rcx,2)
    5aba:	4d 01 f4             	add    %r14,%r12
    5abd:	48 83 c1 10          	add    $0x10,%rcx
    5ac1:	49 ff cd             	dec    %r13
    5ac4:	75 9a                	jne    5a60 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x220>
    5ac6:	0f b6 5d d7          	movzbl -0x29(%rbp),%ebx
    5aca:	84 db                	test   %bl,%bl
    5acc:	4c 8b 75 c0          	mov    -0x40(%rbp),%r14
    5ad0:	48 8b 75 c8          	mov    -0x38(%rbp),%rsi
    5ad4:	4c 8b 4d a8          	mov    -0x58(%rbp),%r9
    5ad8:	75 23                	jne    5afd <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x2bd>
    5ada:	80 7d d6 01          	cmpb   $0x1,-0x2a(%rbp)
    5ade:	0f 94 c1             	sete   %cl
    5ae1:	49 81 fc 01 10 00 00 	cmp    $0x1001,%r12
    5ae8:	0f 93 c2             	setae  %dl
    5aeb:	4c 3b 65 a0          	cmp    -0x60(%rbp),%r12
    5aef:	0f 87 af fd ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5af5:	20 d1                	and    %dl,%cl
    5af7:	0f 85 a7 fd ff ff    	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5afd:	41 c7 01 40 00 00 00 	movl   $0x40,(%r9)
    5b04:	48 8b 8d 68 ff ff ff 	mov    -0x98(%rbp),%rcx
    5b0b:	49 89 49 08          	mov    %rcx,0x8(%r9)
    5b0f:	49 8b 08             	mov    (%r8),%rcx
    5b12:	49 89 49 10          	mov    %rcx,0x10(%r9)
    5b16:	41 8b 49 04          	mov    0x4(%r9),%ecx
    5b1a:	41 0f b6 50 28       	movzbl 0x28(%r8),%edx
    5b1f:	c1 e2 05             	shl    $0x5,%edx
    5b22:	83 e1 d0             	and    $0xffffffd0,%ecx
    5b25:	03 4d bc             	add    -0x44(%rbp),%ecx
    5b28:	01 d1                	add    %edx,%ecx
    5b2a:	83 c1 06             	add    $0x6,%ecx
    5b2d:	41 89 49 04          	mov    %ecx,0x4(%r9)
    5b31:	4d 89 51 18          	mov    %r10,0x18(%r9)
    5b35:	41 89 71 20          	mov    %esi,0x20(%r9)
    5b39:	84 db                	test   %bl,%bl
    5b3b:	0f 84 e0 00 00 00    	je     5c21 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x3e1>
    5b41:	4c 89 f1             	mov    %r14,%rcx
    5b44:	48 c1 e1 05          	shl    $0x5,%rcx
    5b48:	0f 29 84 0d 50 f1 ff 	movaps %xmm0,-0xeb0(%rbp,%rcx,1)
    5b4f:	ff
    5b50:	0f 29 84 0d 40 f1 ff 	movaps %xmm0,-0xec0(%rbp,%rcx,1)
    5b57:	ff
    5b58:	48 83 7d b0 00       	cmpq   $0x0,-0x50(%rbp)
    5b5d:	0f 84 41 fd ff ff    	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5b63:	4d 8b 68 18          	mov    0x18(%r8),%r13
    5b67:	48 8b 55 88          	mov    -0x78(%rbp),%rdx
    5b6b:	4c 29 ea             	sub    %r13,%rdx
    5b6e:	0f 82 30 fd ff ff    	jb     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5b74:	49 39 d4             	cmp    %rdx,%r12
    5b77:	0f 87 27 fd ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5b7d:	45 31 c9             	xor    %r9d,%r9d
    5b80:	80 fb 02             	cmp    $0x2,%bl
    5b83:	0f 94 c3             	sete   %bl
    5b86:	0f 95 c2             	setne  %dl
    5b89:	48 83 7d c8 01       	cmpq   $0x1,-0x38(%rbp)
    5b8e:	41 0f 95 c6          	setne  %r14b
    5b92:	41 84 de             	test   %bl,%r14b
    5b95:	0f 85 09 fd ff ff    	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5b9b:	41 88 d1             	mov    %dl,%r9b
    5b9e:	4e 3b a4 cf 68 07 00 	cmp    0x768(%rdi,%r9,8),%r12
    5ba5:	00
    5ba6:	0f 87 f8 fc ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5bac:	48 8d 04 29          	lea    (%rcx,%rbp,1),%rax
    5bb0:	48 05 40 f1 ff ff    	add    $0xfffffffffffff140,%rax
    5bb6:	4c 03 6d 90          	add    -0x70(%rbp),%r13
    5bba:	4c 03 6d 98          	add    -0x68(%rbp),%r13
    5bbe:	4c 89 28             	mov    %r13,(%rax)
    5bc1:	44 89 60 08          	mov    %r12d,0x8(%rax)
    5bc5:	48 8b 4d b0          	mov    -0x50(%rbp),%rcx
    5bc9:	48 89 48 10          	mov    %rcx,0x10(%rax)
    5bcd:	80 7d d7 01          	cmpb   $0x1,-0x29(%rbp)
    5bd1:	b9 10 00 00 00       	mov    $0x10,%ecx
    5bd6:	ba 01 00 00 00       	mov    $0x1,%edx
    5bdb:	0f 44 ca             	cmove  %edx,%ecx
    5bde:	4c 8b 4d a8          	mov    -0x58(%rbp),%r9
    5be2:	41 89 09             	mov    %ecx,(%r9)
    5be5:	41 0f 29 41 20       	movaps %xmm0,0x20(%r9)
    5bea:	41 0f 29 41 30       	movaps %xmm0,0x30(%r9)
    5bef:	48 89 c1             	mov    %rax,%rcx
    5bf2:	49 0f 44 ca          	cmove  %r10,%rcx
    5bf6:	48 8b 75 c8          	mov    -0x38(%rbp),%rsi
    5bfa:	0f 45 f2             	cmovne %edx,%esi
    5bfd:	49 89 49 18          	mov    %rcx,0x18(%r9)
    5c01:	41 89 71 20          	mov    %esi,0x20(%r9)
    5c05:	4c 0f 44 d0          	cmove  %rax,%r10
    5c09:	4d 89 51 28          	mov    %r10,0x28(%r9)
    5c0d:	41 c7 41 30 01 00 00 	movl   $0x1,0x30(%r9)
    5c14:	00
    5c15:	49 8b 40 20          	mov    0x20(%r8),%rax
    5c19:	49 89 41 40          	mov    %rax,0x40(%r9)
    5c1d:	4c 8b 75 c0          	mov    -0x40(%rbp),%r14
    5c21:	49 ff c6             	inc    %r14
    5c24:	4b 8d 04 b6          	lea    (%r14,%r14,4),%rax
    5c28:	48 c1 e0 04          	shl    $0x4,%rax
    5c2c:	48 01 e8             	add    %rbp,%rax
    5c2f:	48 05 40 f5 ff ff    	add    $0xfffffffffffff540,%rax
    5c35:	49 81 c7 00 01 00 00 	add    $0x100,%r15
    5c3c:	4c 8b 95 60 ff ff ff 	mov    -0xa0(%rbp),%r10
    5c43:	48 8b 95 70 ff ff ff 	mov    -0x90(%rbp),%rdx
    5c4a:	49 39 d6             	cmp    %rdx,%r14
    5c4d:	b9 00 00 00 00       	mov    $0x0,%ecx
    5c52:	48 0f 43 c1          	cmovae %rcx,%rax
    5c56:	49 89 41 48          	mov    %rax,0x48(%r9)
    5c5a:	48 8b b5 78 ff ff ff 	mov    -0x88(%rbp),%rsi
    5c61:	4c 8b 4d 80          	mov    -0x80(%rbp),%r9
    5c65:	0f b6 5d d5          	movzbl -0x2b(%rbp),%ebx
    5c69:	0f 85 f4 fc ff ff    	jne    5963 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x123>
    5c6f:	48 c7 85 48 ff ff ff 	movq   $0x0,-0xb8(%rbp)
    5c76:	00 00 00 00
    5c7a:	48 8b 47 78          	mov    0x78(%rdi),%rax
    5c7e:	48 8d b5 40 f5 ff ff 	lea    -0xac0(%rbp),%rsi
    5c85:	48 8d 95 48 ff ff ff 	lea    -0xb8(%rbp),%rdx
    5c8c:	4c 89 cf             	mov    %r9,%rdi
    5c8f:	ff 90 d0 00 00 00    	call   *0xd0(%rax)
    5c95:	85 c0                	test   %eax,%eax
    5c97:	0f 95 c0             	setne  %al
    5c9a:	00 c0                	add    %al,%al
    5c9c:	e9 03 fc ff ff       	jmp    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5ca1:	48 89 c7             	mov    %rax,%rdi
    5ca4:	e8 00 00 00 00       	call   5ca9 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x469>
    5ca9:	0f 1f 80 00 00 00 00 	nopl   0x0(%rax)

0000000000005cb0 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)>:
    5cb0:	55                   	push   %rbp
    5cb1:	48 89 e5             	mov    %rsp,%rbp
    5cb4:	41 57                	push   %r15
    5cb6:	41 56                	push   %r14
    5cb8:	41 55                	push   %r13
    5cba:	41 54                	push   %r12
    5cbc:	53                   	push   %rbx
    5cbd:	48 81 ec 18 08 00 00 	sub    $0x818,%rsp
    5cc4:	b0 02                	mov    $0x2,%al
    5cc6:	80 bf 38 07 00 00 01 	cmpb   $0x1,0x738(%rdi)
    5ccd:	0f 85 5f 01 00 00    	jne    5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5cd3:	48 8d 4a df          	lea    -0x21(%rdx),%rcx
    5cd7:	48 83 f9 e0          	cmp    $0xffffffffffffffe0,%rcx
    5cdb:	0f 82 51 01 00 00    	jb     5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5ce1:	48 85 f6             	test   %rsi,%rsi
    5ce4:	0f 84 48 01 00 00    	je     5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5cea:	80 bf 39 07 00 00 00 	cmpb   $0x0,0x739(%rdi)
    5cf1:	0f 85 3b 01 00 00    	jne    5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5cf7:	48 83 bf 88 00 00 00 	cmpq   $0x0,0x88(%rdi)
    5cfe:	00
    5cff:	74 2b                	je     5d2c <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x7c>
    5d01:	48 8b 8f 98 00 00 00 	mov    0x98(%rdi),%rcx
    5d08:	0f b6 49 0c          	movzbl 0xc(%rcx),%ecx
    5d0c:	f6 c1 01             	test   $0x1,%cl
    5d0f:	0f 85 1d 01 00 00    	jne    5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5d15:	48 8b 8f 88 00 00 00 	mov    0x88(%rdi),%rcx
    5d1c:	0f b6 89 d0 09 00 00 	movzbl 0x9d0(%rcx),%ecx
    5d23:	f6 c1 01             	test   $0x1,%cl
    5d26:	0f 85 06 01 00 00    	jne    5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5d2c:	48 8b 87 d8 06 00 00 	mov    0x6d8(%rdi),%rax
    5d33:	48 89 45 d0          	mov    %rax,-0x30(%rbp)
    5d37:	4c 8b 87 28 07 00 00 	mov    0x728(%rdi),%r8
    5d3e:	4c 8b 8f 30 07 00 00 	mov    0x730(%rdi),%r9
    5d45:	49 89 d2             	mov    %rdx,%r10
    5d48:	49 f7 da             	neg    %r10
    5d4b:	4c 8d 9d e0 fb ff ff 	lea    -0x420(%rbp),%r11
    5d52:	48 83 c6 10          	add    $0x10,%rsi
    5d56:	bb 01 00 00 00       	mov    $0x1,%ebx
    5d5b:	4c 8d b5 c0 f7 ff ff 	lea    -0x840(%rbp),%r14
    5d62:	0f 57 c0             	xorps  %xmm0,%xmm0
    5d65:	66 66 2e 0f 1f 84 00 	data16 cs nopw 0x0(%rax,%rax,1)
    5d6c:	00 00 00 00
    5d70:	41 0f 29 43 e0       	movaps %xmm0,-0x20(%r11)
    5d75:	41 0f 29 46 10       	movaps %xmm0,0x10(%r14)
    5d7a:	41 0f 29 06          	movaps %xmm0,(%r14)
    5d7e:	4c 8b 7e f8          	mov    -0x8(%rsi),%r15
    5d82:	b0 02                	mov    $0x2,%al
    5d84:	4d 39 f8             	cmp    %r15,%r8
    5d87:	0f 87 a5 00 00 00    	ja     5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5d8d:	4d 89 fc             	mov    %r15,%r12
    5d90:	4d 29 c4             	sub    %r8,%r12
    5d93:	4d 89 cd             	mov    %r9,%r13
    5d96:	4d 29 e5             	sub    %r12,%r13
    5d99:	0f 82 93 00 00 00    	jb     5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5d9f:	48 8b 0e             	mov    (%rsi),%rcx
    5da2:	49 89 cc             	mov    %rcx,%r12
    5da5:	49 c1 ec 20          	shr    $0x20,%r12
    5da9:	0f 85 83 00 00 00    	jne    5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5daf:	49 39 cd             	cmp    %rcx,%r13
    5db2:	72 7e                	jb     5e32 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x182>
    5db4:	4d 89 3e             	mov    %r15,(%r14)
    5db7:	41 89 4e 08          	mov    %ecx,0x8(%r14)
    5dbb:	48 8b 45 d0          	mov    -0x30(%rbp),%rax
    5dbf:	49 89 46 10          	mov    %rax,0x10(%r14)
    5dc3:	48 8b 46 f0          	mov    -0x10(%rsi),%rax
    5dc7:	49 89 43 f0          	mov    %rax,-0x10(%r11)
    5dcb:	4d 89 73 e0          	mov    %r14,-0x20(%r11)
    5dcf:	48 39 d3             	cmp    %rdx,%rbx
    5dd2:	b8 00 00 00 00       	mov    $0x0,%eax
    5dd7:	49 0f 42 c3          	cmovb  %r11,%rax
    5ddb:	41 c7 43 e8 01 00 00 	movl   $0x1,-0x18(%r11)
    5de2:	00
    5de3:	49 89 43 f8          	mov    %rax,-0x8(%r11)
    5de7:	49 8d 04 1a          	lea    (%r10,%rbx,1),%rax
    5deb:	48 ff c0             	inc    %rax
    5dee:	48 ff c3             	inc    %rbx
    5df1:	49 83 c3 20          	add    $0x20,%r11
    5df5:	48 83 c6 18          	add    $0x18,%rsi
    5df9:	49 83 c6 20          	add    $0x20,%r14
    5dfd:	48 83 f8 01          	cmp    $0x1,%rax
    5e01:	0f 85 69 ff ff ff    	jne    5d70 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0xc0>
    5e07:	48 c7 45 c8 00 00 00 	movq   $0x0,-0x38(%rbp)
    5e0e:	00
    5e0f:	48 8b 47 78          	mov    0x78(%rdi),%rax
    5e13:	48 8b bf c0 06 00 00 	mov    0x6c0(%rdi),%rdi
    5e1a:	48 8d b5 c0 fb ff ff 	lea    -0x440(%rbp),%rsi
    5e21:	48 8d 55 c8          	lea    -0x38(%rbp),%rdx
    5e25:	ff 90 d8 00 00 00    	call   *0xd8(%rax)
    5e2b:	85 c0                	test   %eax,%eax
    5e2d:	0f 95 c0             	setne  %al
    5e30:	00 c0                	add    %al,%al
    5e32:	48 81 c4 18 08 00 00 	add    $0x818,%rsp
    5e39:	5b                   	pop    %rbx
    5e3a:	41 5c                	pop    %r12
    5e3c:	41 5d                	pop    %r13
    5e3e:	41 5e                	pop    %r14
    5e40:	41 5f                	pop    %r15
    5e42:	5d                   	pop    %rbp
    5e43:	c3                   	ret
    5e44:	48 89 c7             	mov    %rax,%rdi
    5e47:	e8 00 00 00 00       	call   5e4c <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x19c>
    5e4c:	0f 1f 40 00          	nopl   0x0(%rax)
