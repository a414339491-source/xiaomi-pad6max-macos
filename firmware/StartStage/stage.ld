/* Single flat PIE image: header, code, RLE sprites, relocations, data and stack. */
ENTRY(_head)
SECTIONS {
  . = 0;
  .head : { *(.head) }
  .text : { *(.text .text.*) }
  .rodata : { *(.rodata .rodata.*) }
  .rela.dyn : { rela_start = .; *(.rela .rela.*) rela_end = .; }
  .data : ALIGN(4096) { *(.data .data.*) *(.got .got.plt) *(.bss .bss.* COMMON) . = ALIGN(4096); stage_end = .; }
  /DISCARD/ : { *(.dynsym) *(.dynstr) *(.hash) *(.gnu.hash) *(.dynamic) *(.interp) *(.comment) *(.note*) *(.eh_frame*) *(.ARM*) }
}
