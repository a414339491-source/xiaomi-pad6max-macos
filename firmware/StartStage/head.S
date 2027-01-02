// SPDX-License-Identifier: BSD-2-Clause-Patent
// YudiStartStage ARM64 entry: standard Linux ARM64 Image header ("ARM\x64" at +56)
// with YDSTART1 start_table at +0x40. Self-relocates via R_AARCH64_RELATIVE, installs
// fault vector fallback to start_table.uefi, calls start_main(), cleans caches + disables
// MMU, and branches to the chosen OS (macOS UEFI, Setup UEFI, or stock Android GKI).
	.section .head, "ax"
	.globl _head
_head:
	b	begin
	.long	0
	.quad	0xa7100000
	.globl image_bytes
image_bytes:
	.quad	0                       // filled in by yudi_start_image.py
	.quad	0, 0, 0, 0
	.ascii	"ARM\x64"
	.long	0
	.globl start_table
start_table:                            // 0x40, struct start_table (YDSTART1)
	.fill	0x1000 - 0x40, 1, 0

	.section .text, "ax"
begin:
	mov	x19, x0
	msr	daifset, #15
	mrs	x9, CurrentEL
	cmp	x9, #4
	b.ne	plain
	mrs	x9, sctlr_el1
	tbnz	x9, #0, plain
	adrp	x9, stack_end
	add	x9, x9, :lo12:stack_end
	mov	sp, x9
	bl	drop_stage
	adrp	x9, saved_fdt
	str	x19, [x9, :lo12:saved_fdt]
	adrp	x20, _head
	adrp	x10, rela_start
	add	x10, x10, :lo12:rela_start
	adrp	x11, rela_end
	add	x11, x11, :lo12:rela_end
1:	cmp	x10, x11
	b.hs	2f
	ldp	x12, x13, [x10], #16    // offset, kind
	ldr	x14, [x10], #8          // addend
	cmp	x13, #1027              // R_AARCH64_RELATIVE
	b.ne	1b
	add	x14, x14, x20
	str	x14, [x20, x12]
	b	1b
2:	bl	drop_stage
	ic	iallu
	dsb	sy
	adrp	x9, vectors
	add	x9, x9, :lo12:vectors
	msr	vbar_el1, x9
	isb
	mov	x0, x19
	mov	x1, x20
	bl	start_main              // returns entry->at in x0, entry->fdt in x1
	mov	x21, x0
	mov	x19, x1
	bl	mmu_off
	mov	x9, x21
	b	go

plain:
	adrp	x20, _head
uefi_fallback:
	add	x9, x20, #0x40
	ldr	x9, [x9, #16]           // start_table.uefi.at
	add	x9, x20, x9
go:	mov	x0, x19
	mov	x1, xzr
	mov	x2, xzr
	mov	x3, xzr
	dsb	sy
	ic	iallu
	dsb	sy
	isb
	br	x9

	.globl mmu_off
mmu_off:
	mrs	x9, sctlr_el1
	tbz	x9, #0, 3f
	mov	x15, x30
	mov	x14, #0x1005            // M, C, I
	bic	x9, x9, x14
	dsb	sy
	msr	sctlr_el1, x9
	isb
	bl	drop_stage
	tlbi	vmalle1
	ic	iallu
	dsb	sy
	isb
	mov	x30, x15
3:	ret

drop_stage:
	adrp	x10, _head
	adrp	x11, stage_end
	add	x11, x11, :lo12:stage_end
	mrs	x12, ctr_el0
	ubfx	x12, x12, #16, #4
	mov	x13, #4
	lsl	x12, x13, x12
1:	dc	civac, x10
	add	x10, x10, x12
	cmp	x10, x11
	b.lo	1b
	dsb	sy
	ret

fault:	bl	mmu_off
	adrp	x20, _head
	adrp	x9, saved_fdt
	ldr	x19, [x9, :lo12:saved_fdt]
	b	uefi_fallback

	.balign	2048
vectors:
	.rept	16
	b	fault
	.balign	128
	.endr

	.section .data, "aw"
	.balign	16
saved_fdt:
	.quad	0
	.balign	16
	.fill	32768, 1, 0
stack_end:
