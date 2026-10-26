0000000000005840 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)>:
    5840:	55                   	push   %rbp
    5841:	48 89 e5             	mov    %rsp,%rbp
    5844:	41 57                	push   %r15
    5846:	41 56                	push   %r14
    5848:	41 55                	push   %r13
    584a:	41 54                	push   %r12
    584c:	53                   	push   %rbx
    584d:	48 81 ec 88 42 00 00 	sub    $0x4288,%rsp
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
    58a4:	48 81 c4 88 42 00 00 	add    $0x4288,%rsp
    58ab:	5b                   	pop    %rbx
    58ac:	41 5c                	pop    %r12
    58ae:	41 5d                	pop    %r13
    58b0:	41 5e                	pop    %r14
    58b2:	41 5f                	pop    %r15
    58b4:	5d                   	pop    %rbp
    58b5:	c3                   	ret
    58b6:	4c 8b b7 c8 06 00 00 	mov    0x6c8(%rdi),%r14
    58bd:	0f b6 47 6d          	movzbl 0x6d(%rdi),%eax
    58c1:	88 45 d6             	mov    %al,-0x2a(%rbp)
    58c4:	44 0f b6 af 10 01 00 	movzbl 0x110(%rdi),%r13d
    58cb:	00
    58cc:	31 c0                	xor    %eax,%eax
    58ce:	41 80 fd 02          	cmp    $0x2,%r13b
    58d2:	0f 94 c0             	sete   %al
    58d5:	4c 8b 9f 28 07 00 00 	mov    0x728(%rdi),%r11
    58dc:	48 8b 8f 30 07 00 00 	mov    0x730(%rdi),%rcx
    58e3:	48 89 8d 58 ff ff ff 	mov    %rcx,-0xa8(%rbp)
    58ea:	48 8b 8f d8 06 00 00 	mov    0x6d8(%rdi),%rcx
    58f1:	48 89 8d 60 ff ff ff 	mov    %rcx,-0xa0(%rbp)
    58f8:	48 8b 8f 60 07 00 00 	mov    0x760(%rdi),%rcx
    58ff:	48 89 4d a8          	mov    %rcx,-0x58(%rbp)
    5903:	48 8b 8f d0 06 00 00 	mov    0x6d0(%rdi),%rcx
    590a:	48 89 8d 70 ff ff ff 	mov    %rcx,-0x90(%rbp)
    5911:	c1 e0 03             	shl    $0x3,%eax
    5914:	89 45 d0             	mov    %eax,-0x30(%rbp)
    5917:	48 8b 87 f0 06 00 00 	mov    0x6f0(%rdi),%rax
    591e:	48 89 45 c8          	mov    %rax,-0x38(%rbp)
    5922:	48 8b 87 18 07 00 00 	mov    0x718(%rdi),%rax
    5929:	48 89 45 90          	mov    %rax,-0x70(%rbp)
    592d:	48 8b 87 00 07 00 00 	mov    0x700(%rdi),%rax
    5934:	48 89 45 98          	mov    %rax,-0x68(%rbp)
    5938:	48 8b 87 10 07 00 00 	mov    0x710(%rdi),%rax
    593f:	48 89 45 a0          	mov    %rax,-0x60(%rbp)
    5943:	0f 57 c0             	xorps  %xmm0,%xmm0
    5946:	4c 8d 7e 38          	lea    0x38(%rsi),%r15
    594a:	45 31 d2             	xor    %r10d,%r10d
    594d:	31 db                	xor    %ebx,%ebx
    594f:	48 89 95 78 ff ff ff 	mov    %rdx,-0x88(%rbp)
    5956:	48 89 75 80          	mov    %rsi,-0x80(%rbp)
    595a:	4c 89 75 88          	mov    %r14,-0x78(%rbp)
    595e:	44 88 6d d5          	mov    %r13b,-0x2b(%rbp)
    5962:	49 89 d8             	mov    %rbx,%r8
    5965:	49 c1 e0 08          	shl    $0x8,%r8
    5969:	4a 8b 4c 06 08       	mov    0x8(%rsi,%r8,1),%rcx
    596e:	b0 02                	mov    $0x2,%al
    5970:	48 85 c9             	test   %rcx,%rcx
    5973:	0f 84 2b ff ff ff    	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5979:	48 83 f9 0d          	cmp    $0xd,%rcx
    597d:	0f 87 21 ff ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5983:	45 0f b6 4e 3d       	movzbl 0x3d(%r14),%r9d
    5988:	4c 39 c9             	cmp    %r9,%rcx
    598b:	0f 87 13 ff ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5991:	48 89 5d b8          	mov    %rbx,-0x48(%rbp)
    5995:	49 01 f0             	add    %rsi,%r8
    5998:	41 80 fd 01          	cmp    $0x1,%r13b
    599c:	41 0f 94 c1          	sete   %r9b
    59a0:	41 80 fd 02          	cmp    $0x2,%r13b
    59a4:	0f 94 c2             	sete   %dl
    59a7:	41 0f b6 70 10       	movzbl 0x10(%r8),%esi
    59ac:	40 84 f6             	test   %sil,%sil
    59af:	41 0f 95 c4          	setne  %r12b
    59b3:	48 83 f9 03          	cmp    $0x3,%rcx
    59b7:	41 0f 93 c5          	setae  %r13b
    59bb:	40 80 fe 02          	cmp    $0x2,%sil
    59bf:	0f 95 c3             	setne  %bl
    59c2:	40 88 75 d7          	mov    %sil,-0x29(%rbp)
    59c6:	40 80 fe 01          	cmp    $0x1,%sil
    59ca:	40 0f 95 c6          	setne  %sil
    59ce:	45 84 e5             	test   %r12b,%r13b
    59d1:	0f 85 cd fe ff ff    	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    59d7:	08 d3                	or     %dl,%bl
    59d9:	0f 84 c5 fe ff ff    	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    59df:	44 08 ce             	or     %r9b,%sil
    59e2:	0f 84 bc fe ff ff    	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    59e8:	4a 8d 14 11          	lea    (%rcx,%r10,1),%rdx
    59ec:	48 89 95 68 ff ff ff 	mov    %rdx,-0x98(%rbp)
    59f3:	49 c1 e2 05          	shl    $0x5,%r10
    59f7:	49 8d 14 2a          	lea    (%r10,%rbp,1),%rdx
    59fb:	48 81 c2 50 bd ff ff 	add    $0xffffffffffffbd50,%rdx
    5a02:	48 89 55 c0          	mov    %rdx,-0x40(%rbp)
    5a06:	48 8d 95 68 bd ff ff 	lea    -0x4298(%rbp),%rdx
    5a0d:	49 01 d2             	add    %rdx,%r10
    5a10:	45 31 e4             	xor    %r12d,%r12d
    5a13:	49 89 cd             	mov    %rcx,%r13
    5a16:	45 31 c9             	xor    %r9d,%r9d
    5a19:	0f 1f 80 00 00 00 00 	nopl   0x0(%rax)
    5a20:	4b 8b 54 27 f8       	mov    -0x8(%r15,%r12,1),%rdx
    5a25:	49 39 d3             	cmp    %rdx,%r11
    5a28:	0f 87 76 fe ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5a2e:	48 89 d6             	mov    %rdx,%rsi
    5a31:	4c 29 de             	sub    %r11,%rsi
    5a34:	48 8b 9d 58 ff ff ff 	mov    -0xa8(%rbp),%rbx
    5a3b:	48 29 f3             	sub    %rsi,%rbx
    5a3e:	0f 82 60 fe ff ff    	jb     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5a44:	4f 8b 34 27          	mov    (%r15,%r12,1),%r14
    5a48:	4c 89 f6             	mov    %r14,%rsi
    5a4b:	48 c1 ee 20          	shr    $0x20,%rsi
    5a4f:	0f 85 4f fe ff ff    	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5a55:	4c 39 f3             	cmp    %r14,%rbx
    5a58:	0f 82 46 fe ff ff    	jb     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5a5e:	4b 89 54 62 e8       	mov    %rdx,-0x18(%r10,%r12,2)
    5a63:	47 89 74 62 f0       	mov    %r14d,-0x10(%r10,%r12,2)
    5a68:	48 8b 95 60 ff ff ff 	mov    -0xa0(%rbp),%rdx
    5a6f:	4b 89 54 62 f8       	mov    %rdx,-0x8(%r10,%r12,2)
    5a74:	4b c7 04 62 00 00 00 	movq   $0x0,(%r10,%r12,2)
    5a7b:	00
    5a7c:	4d 01 f1             	add    %r14,%r9
    5a7f:	49 83 c4 10          	add    $0x10,%r12
    5a83:	49 ff cd             	dec    %r13
    5a86:	75 98                	jne    5a20 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x1e0>
    5a88:	44 0f b6 75 d7       	movzbl -0x29(%rbp),%r14d
    5a8d:	45 84 f6             	test   %r14b,%r14b
    5a90:	44 0f b6 6d d5       	movzbl -0x2b(%rbp),%r13d
    5a95:	48 8b 5d b8          	mov    -0x48(%rbp),%rbx
    5a99:	75 2a                	jne    5ac5 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x285>
    5a9b:	80 7d d6 01          	cmpb   $0x1,-0x2a(%rbp)
    5a9f:	0f 94 c2             	sete   %dl
    5aa2:	49 81 f9 01 10 00 00 	cmp    $0x1001,%r9
    5aa9:	40 0f 93 c6          	setae  %sil
    5aad:	4c 3b 4d a8          	cmp    -0x58(%rbp),%r9
    5ab1:	0f 87 ed fd ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5ab7:	40 20 f2             	and    %sil,%dl
    5aba:	44 0f b6 75 d7       	movzbl -0x29(%rbp),%r14d
    5abf:	0f 85 df fd ff ff    	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5ac5:	48 8d 14 9b          	lea    (%rbx,%rbx,4),%rdx
    5ac9:	48 c1 e2 04          	shl    $0x4,%rdx
    5acd:	0f 29 84 15 50 f5 ff 	movaps %xmm0,-0xab0(%rbp,%rdx,1)
    5ad4:	ff
    5ad5:	0f 29 84 15 90 f5 ff 	movaps %xmm0,-0xa70(%rbp,%rdx,1)
    5adc:	ff
    5add:	0f 29 84 15 80 f5 ff 	movaps %xmm0,-0xa80(%rbp,%rdx,1)
    5ae4:	ff
    5ae5:	0f 29 84 15 70 f5 ff 	movaps %xmm0,-0xa90(%rbp,%rdx,1)
    5aec:	ff
    5aed:	0f 29 84 15 60 f5 ff 	movaps %xmm0,-0xaa0(%rbp,%rdx,1)
    5af4:	ff
    5af5:	c7 84 15 50 f5 ff ff 	movl   $0x40,-0xab0(%rbp,%rdx,1)
    5afc:	40 00 00 00
    5b00:	48 8b b5 70 ff ff ff 	mov    -0x90(%rbp),%rsi
    5b07:	48 89 b4 15 58 f5 ff 	mov    %rsi,-0xaa8(%rbp,%rdx,1)
    5b0e:	ff
    5b0f:	49 8b 30             	mov    (%r8),%rsi
    5b12:	48 89 b4 15 60 f5 ff 	mov    %rsi,-0xaa0(%rbp,%rdx,1)
    5b19:	ff
    5b1a:	8b b4 15 54 f5 ff ff 	mov    -0xaac(%rbp,%rdx,1),%esi
    5b21:	45 0f b6 50 28       	movzbl 0x28(%r8),%r10d
    5b26:	41 c1 e2 05          	shl    $0x5,%r10d
    5b2a:	83 e6 d0             	and    $0xffffffd0,%esi
    5b2d:	03 75 d0             	add    -0x30(%rbp),%esi
    5b30:	4c 8d 24 2a          	lea    (%rdx,%rbp,1),%r12
    5b34:	49 81 c4 50 f5 ff ff 	add    $0xfffffffffffff550,%r12
    5b3b:	41 8d 74 32 06       	lea    0x6(%r10,%rsi,1),%esi
    5b40:	89 b4 15 54 f5 ff ff 	mov    %esi,-0xaac(%rbp,%rdx,1)
    5b47:	48 8b 75 c0          	mov    -0x40(%rbp),%rsi
    5b4b:	48 89 b4 15 68 f5 ff 	mov    %rsi,-0xa98(%rbp,%rdx,1)
    5b52:	ff
    5b53:	89 8c 15 70 f5 ff ff 	mov    %ecx,-0xa90(%rbp,%rdx,1)
    5b5a:	45 84 f6             	test   %r14b,%r14b
    5b5d:	0f 84 f4 00 00 00    	je     5c57 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x417>
    5b63:	48 83 7d c8 00       	cmpq   $0x0,-0x38(%rbp)
    5b68:	0f 84 36 fd ff ff    	je     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5b6e:	4d 8b 50 18          	mov    0x18(%r8),%r10
    5b72:	48 8b 55 90          	mov    -0x70(%rbp),%rdx
    5b76:	4c 29 d2             	sub    %r10,%rdx
    5b79:	0f 82 25 fd ff ff    	jb     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5b7f:	49 39 d1             	cmp    %rdx,%r9
    5b82:	0f 87 1c fd ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5b88:	4c 89 65 b0          	mov    %r12,-0x50(%rbp)
    5b8c:	31 d2                	xor    %edx,%edx
    5b8e:	41 80 fe 02          	cmp    $0x2,%r14b
    5b92:	0f 94 c3             	sete   %bl
    5b95:	40 0f 95 c6          	setne  %sil
    5b99:	48 83 f9 01          	cmp    $0x1,%rcx
    5b9d:	41 0f 95 c6          	setne  %r14b
    5ba1:	41 84 de             	test   %bl,%r14b
    5ba4:	0f 85 fa fc ff ff    	jne    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5baa:	40 88 f2             	mov    %sil,%dl
    5bad:	4c 3b 8c d7 68 07 00 	cmp    0x768(%rdi,%rdx,8),%r9
    5bb4:	00
    5bb5:	0f 87 e9 fc ff ff    	ja     58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5bbb:	4c 03 55 98          	add    -0x68(%rbp),%r10
    5bbf:	4c 03 55 a0          	add    -0x60(%rbp),%r10
    5bc3:	48 8b 5d b8          	mov    -0x48(%rbp),%rbx
    5bc7:	48 89 d8             	mov    %rbx,%rax
    5bca:	48 c1 e0 05          	shl    $0x5,%rax
    5bce:	4c 89 94 05 50 f1 ff 	mov    %r10,-0xeb0(%rbp,%rax,1)
    5bd5:	ff
    5bd6:	44 89 8c 05 58 f1 ff 	mov    %r9d,-0xea8(%rbp,%rax,1)
    5bdd:	ff
    5bde:	48 8b 55 c8          	mov    -0x38(%rbp),%rdx
    5be2:	48 89 94 05 60 f1 ff 	mov    %rdx,-0xea0(%rbp,%rax,1)
    5be9:	ff
    5bea:	48 c7 84 05 68 f1 ff 	movq   $0x0,-0xe98(%rbp,%rax,1)
    5bf1:	ff 00 00 00 00
    5bf6:	48 01 e8             	add    %rbp,%rax
    5bf9:	48 05 50 f1 ff ff    	add    $0xfffffffffffff150,%rax
    5bff:	80 7d d7 01          	cmpb   $0x1,-0x29(%rbp)
    5c03:	ba 10 00 00 00       	mov    $0x10,%edx
    5c08:	be 01 00 00 00       	mov    $0x1,%esi
    5c0d:	0f 44 d6             	cmove  %esi,%edx
    5c10:	4c 8b 65 b0          	mov    -0x50(%rbp),%r12
    5c14:	41 89 14 24          	mov    %edx,(%r12)
    5c18:	41 0f 29 44 24 20    	movaps %xmm0,0x20(%r12)
    5c1e:	41 0f 29 44 24 30    	movaps %xmm0,0x30(%r12)
    5c24:	48 89 c2             	mov    %rax,%rdx
    5c27:	4c 8b 4d c0          	mov    -0x40(%rbp),%r9
    5c2b:	49 0f 44 d1          	cmove  %r9,%rdx
    5c2f:	0f 45 ce             	cmovne %esi,%ecx
    5c32:	49 89 54 24 18       	mov    %rdx,0x18(%r12)
    5c37:	41 89 4c 24 20       	mov    %ecx,0x20(%r12)
    5c3c:	4c 0f 44 c8          	cmove  %rax,%r9
    5c40:	4d 89 4c 24 28       	mov    %r9,0x28(%r12)
    5c45:	41 c7 44 24 30 01 00 	movl   $0x1,0x30(%r12)
    5c4c:	00 00
    5c4e:	49 8b 40 20          	mov    0x20(%r8),%rax
    5c52:	49 89 44 24 40       	mov    %rax,0x40(%r12)
    5c57:	48 ff c3             	inc    %rbx
    5c5a:	48 8d 04 9b          	lea    (%rbx,%rbx,4),%rax
    5c5e:	48 c1 e0 04          	shl    $0x4,%rax
    5c62:	48 01 e8             	add    %rbp,%rax
    5c65:	48 05 50 f5 ff ff    	add    $0xfffffffffffff550,%rax
    5c6b:	49 81 c7 00 01 00 00 	add    $0x100,%r15
    5c72:	4c 8b 95 68 ff ff ff 	mov    -0x98(%rbp),%r10
    5c79:	48 8b 95 78 ff ff ff 	mov    -0x88(%rbp),%rdx
    5c80:	48 39 d3             	cmp    %rdx,%rbx
    5c83:	b9 00 00 00 00       	mov    $0x0,%ecx
    5c88:	48 0f 43 c1          	cmovae %rcx,%rax
    5c8c:	49 89 44 24 48       	mov    %rax,0x48(%r12)
    5c91:	48 8b 75 80          	mov    -0x80(%rbp),%rsi
    5c95:	4c 8b 75 88          	mov    -0x78(%rbp),%r14
    5c99:	0f 85 c3 fc ff ff    	jne    5962 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x122>
    5c9f:	48 c7 85 50 ff ff ff 	movq   $0x0,-0xb0(%rbp)
    5ca6:	00 00 00 00
    5caa:	48 8b 47 78          	mov    0x78(%rdi),%rax
    5cae:	48 8d b5 50 f5 ff ff 	lea    -0xab0(%rbp),%rsi
    5cb5:	48 8d 95 50 ff ff ff 	lea    -0xb0(%rbp),%rdx
    5cbc:	4c 89 f7             	mov    %r14,%rdi
    5cbf:	ff 90 d0 00 00 00    	call   *0xd0(%rax)
    5cc5:	85 c0                	test   %eax,%eax
    5cc7:	0f 95 c0             	setne  %al
    5cca:	00 c0                	add    %al,%al
    5ccc:	e9 d3 fb ff ff       	jmp    58a4 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x64>
    5cd1:	48 89 c7             	mov    %rax,%rdi
    5cd4:	e8 00 00 00 00       	call   5cd9 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::postBatch(apache::thrift::urmalab::WorkRequest const*, unsigned long)+0x499>
    5cd9:	0f 1f 80 00 00 00 00 	nopl   0x0(%rax)

0000000000005ce0 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)>:
    5ce0:	55                   	push   %rbp
    5ce1:	48 89 e5             	mov    %rsp,%rbp
    5ce4:	41 57                	push   %r15
    5ce6:	41 56                	push   %r14
    5ce8:	41 55                	push   %r13
    5cea:	41 54                	push   %r12
    5cec:	53                   	push   %rbx
    5ced:	48 81 ec 18 08 00 00 	sub    $0x818,%rsp
    5cf4:	b0 02                	mov    $0x2,%al
    5cf6:	80 bf 38 07 00 00 01 	cmpb   $0x1,0x738(%rdi)
    5cfd:	0f 85 62 01 00 00    	jne    5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5d03:	48 8d 4a df          	lea    -0x21(%rdx),%rcx
    5d07:	48 83 f9 e0          	cmp    $0xffffffffffffffe0,%rcx
    5d0b:	0f 82 54 01 00 00    	jb     5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5d11:	48 85 f6             	test   %rsi,%rsi
    5d14:	0f 84 4b 01 00 00    	je     5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5d1a:	80 bf 39 07 00 00 00 	cmpb   $0x0,0x739(%rdi)
    5d21:	0f 85 3e 01 00 00    	jne    5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5d27:	48 83 bf 88 00 00 00 	cmpq   $0x0,0x88(%rdi)
    5d2e:	00
    5d2f:	74 2b                	je     5d5c <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x7c>
    5d31:	48 8b 8f 98 00 00 00 	mov    0x98(%rdi),%rcx
    5d38:	0f b6 49 0c          	movzbl 0xc(%rcx),%ecx
    5d3c:	f6 c1 01             	test   $0x1,%cl
    5d3f:	0f 85 20 01 00 00    	jne    5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5d45:	48 8b 8f 88 00 00 00 	mov    0x88(%rdi),%rcx
    5d4c:	0f b6 89 d0 09 00 00 	movzbl 0x9d0(%rcx),%ecx
    5d53:	f6 c1 01             	test   $0x1,%cl
    5d56:	0f 85 09 01 00 00    	jne    5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5d5c:	48 8b 87 d8 06 00 00 	mov    0x6d8(%rdi),%rax
    5d63:	48 89 45 d0          	mov    %rax,-0x30(%rbp)
    5d67:	4c 8b 87 28 07 00 00 	mov    0x728(%rdi),%r8
    5d6e:	4c 8b 8f 30 07 00 00 	mov    0x730(%rdi),%r9
    5d75:	49 89 d2             	mov    %rdx,%r10
    5d78:	49 f7 da             	neg    %r10
    5d7b:	4c 8d 9d e0 fb ff ff 	lea    -0x420(%rbp),%r11
    5d82:	48 83 c6 10          	add    $0x10,%rsi
    5d86:	bb 01 00 00 00       	mov    $0x1,%ebx
    5d8b:	4c 8d b5 c0 f7 ff ff 	lea    -0x840(%rbp),%r14
    5d92:	0f 57 c0             	xorps  %xmm0,%xmm0
    5d95:	66 66 2e 0f 1f 84 00 	data16 cs nopw 0x0(%rax,%rax,1)
    5d9c:	00 00 00 00
    5da0:	4c 8b 7e f8          	mov    -0x8(%rsi),%r15
    5da4:	b0 02                	mov    $0x2,%al
    5da6:	4d 39 f8             	cmp    %r15,%r8
    5da9:	0f 87 b6 00 00 00    	ja     5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5daf:	4d 89 fc             	mov    %r15,%r12
    5db2:	4d 29 c4             	sub    %r8,%r12
    5db5:	4d 89 cd             	mov    %r9,%r13
    5db8:	4d 29 e5             	sub    %r12,%r13
    5dbb:	0f 82 a4 00 00 00    	jb     5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5dc1:	48 8b 0e             	mov    (%rsi),%rcx
    5dc4:	49 89 cc             	mov    %rcx,%r12
    5dc7:	49 c1 ec 20          	shr    $0x20,%r12
    5dcb:	0f 85 94 00 00 00    	jne    5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5dd1:	49 39 cd             	cmp    %rcx,%r13
    5dd4:	0f 82 8b 00 00 00    	jb     5e65 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x185>
    5dda:	4d 89 3e             	mov    %r15,(%r14)
    5ddd:	41 89 4e 08          	mov    %ecx,0x8(%r14)
    5de1:	48 8b 45 d0          	mov    -0x30(%rbp),%rax
    5de5:	49 89 46 10          	mov    %rax,0x10(%r14)
    5de9:	49 c7 46 18 00 00 00 	movq   $0x0,0x18(%r14)
    5df0:	00
    5df1:	41 0f 29 43 e0       	movaps %xmm0,-0x20(%r11)
    5df6:	48 8b 46 f0          	mov    -0x10(%rsi),%rax
    5dfa:	49 89 43 f0          	mov    %rax,-0x10(%r11)
    5dfe:	4d 89 73 e0          	mov    %r14,-0x20(%r11)
    5e02:	48 39 d3             	cmp    %rdx,%rbx
    5e05:	b8 00 00 00 00       	mov    $0x0,%eax
    5e0a:	49 0f 42 c3          	cmovb  %r11,%rax
    5e0e:	41 c7 43 e8 01 00 00 	movl   $0x1,-0x18(%r11)
    5e15:	00
    5e16:	49 89 43 f8          	mov    %rax,-0x8(%r11)
    5e1a:	49 8d 04 1a          	lea    (%r10,%rbx,1),%rax
    5e1e:	48 ff c0             	inc    %rax
    5e21:	48 ff c3             	inc    %rbx
    5e24:	49 83 c3 20          	add    $0x20,%r11
    5e28:	49 83 c6 20          	add    $0x20,%r14
    5e2c:	48 83 c6 18          	add    $0x18,%rsi
    5e30:	48 83 f8 01          	cmp    $0x1,%rax
    5e34:	0f 85 66 ff ff ff    	jne    5da0 <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0xc0>
    5e3a:	48 c7 45 c8 00 00 00 	movq   $0x0,-0x38(%rbp)
    5e41:	00
    5e42:	48 8b 47 78          	mov    0x78(%rdi),%rax
    5e46:	48 8b bf c0 06 00 00 	mov    0x6c0(%rdi),%rdi
    5e4d:	48 8d b5 c0 fb ff ff 	lea    -0x440(%rbp),%rsi
    5e54:	48 8d 55 c8          	lea    -0x38(%rbp),%rdx
    5e58:	ff 90 d8 00 00 00    	call   *0xd8(%rax)
    5e5e:	85 c0                	test   %eax,%eax
    5e60:	0f 95 c0             	setne  %al
    5e63:	00 c0                	add    %al,%al
    5e65:	48 81 c4 18 08 00 00 	add    $0x818,%rsp
    5e6c:	5b                   	pop    %rbx
    5e6d:	41 5c                	pop    %r12
    5e6f:	41 5d                	pop    %r13
    5e71:	41 5e                	pop    %r14
    5e73:	41 5f                	pop    %r15
    5e75:	5d                   	pop    %rbp
    5e76:	c3                   	ret
    5e77:	48 89 c7             	mov    %rax,%rdi
    5e7a:	e8 00 00 00 00       	call   5e7f <apache::thrift::urmalab::(anonymous namespace)::NativeProvider::receiveBatch(apache::thrift::urmalab::ReceiveRequest const*, unsigned long)+0x19f>
    5e7f:	90                   	nop
